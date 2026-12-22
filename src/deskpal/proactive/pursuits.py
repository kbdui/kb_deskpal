"""角色自己的目标。模型决定方向，宿主负责版本、来源、调度和执行边界。"""

from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from deskpal.work.resources import workspace_key
from deskpal.workflow.store import canonical
from .management import AttentionConflict


def page(
    app: Any,
    *,
    id: str = '',
    status: str = 'active',
    offset: int = 0,
    desktop: bool = False,
    limit: int = 3,
    task_id: str = '',
) -> dict:
    with app.store.read_connection() as db:
        app.store.check_privacy(db)
        rows = db.execute(
            """SELECT g.id,g.title,g.revision,g.motivation,g.progress,g.success_criteria,
            g.next_action,g.status,g.decision_reason,g.topic_id,g.updated_at,g.user_paused,g.use_policy,g.workspace_key,
            (SELECT w.progress FROM character_goal_step s JOIN work_stage w USING(attention_id)
             JOIN attention a ON a.id=s.attention_id WHERE s.goal_id=g.id AND s.revision=g.revision
             AND a.status IN ('pending','running') ORDER BY w.number DESC LIMIT 1) AS stage_progress,
            (SELECT a.goal FROM character_goal_step s JOIN attention a ON a.id=s.attention_id
             WHERE s.goal_id=g.id AND s.revision=g.revision AND a.status='pending') AS scheduled_action,
            (SELECT a.due_at FROM character_goal_step s JOIN attention a ON s.attention_id=a.id
             WHERE s.goal_id=g.id AND s.revision=g.revision AND a.status='pending') AS due_at,
            EXISTS(SELECT 1 FROM character_goal_step s JOIN attention a ON a.id=s.attention_id
             JOIN task t ON t.id=a.task_id WHERE s.goal_id=g.id AND s.revision=g.revision
             AND a.status='running' AND t.status IN ('Created','Planning','Running')) AS running,
            (SELECT count(*) FROM character_goal_step s JOIN attention_run r USING(attention_id)
             WHERE s.goal_id=g.id) AS runs
            FROM character_goal g WHERE (? OR g.use_policy='cloud_allowed') AND
            (? OR CASE WHEN ?<>'' THEN g.id=? ELSE g.status=? END)
            ORDER BY CASE g.status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END,
            g.updated_at DESC,g.id LIMIT ? OFFSET ?""",
            (desktop or app._interaction.allow_restricted, desktop, id, id, status, limit + 1, offset),
        ).fetchall()
        items = []
        for raw in rows[:limit]:
            row = dict(raw)
            changed = row.pop('workspace_key') != workspace_key(app)
            row['next_action'] = row.pop('scheduled_action') or row['next_action']
            if row.pop('use_policy') != 'cloud_allowed' and task_id:
                app._humanization.tighten_policy(task_id, observed=True)
            if row['status'] == 'completed':
                receipt = db.execute("""SELECT json_extract(a.result,'$.output.completion') FROM attempt a
                    JOIN character_goal g ON g.last_task=a.task_id
                    WHERE g.id=? AND a.status='Succeeded' AND json_extract(a.result,'$.output.id')=g.id
                    AND json_extract(a.result,'$.tool_name')='character_goal_status'
                    AND json_extract(a.result,'$.output.revision')=g.revision""", (row['id'],)).fetchone()
                import json
                row['completion'] = json.loads(receipt[0]) if receipt and receipt[0] else dict(status='成果待核实')
            if desktop:
                row['category'] = 'pursuit'
                row['creation_dir'] = directory(row['id'])
                row['workspace_changed'] = changed
            items.append(row)
        more = len(rows) > limit
        if desktop:
            return dict(items=items, has_more=more, conditions={})
        return dict(items=items, next_offset=offset + limit if more else None)


def _retire(db, identity: str) -> None:
    db.execute(
        """UPDATE attention SET status='ended' WHERE status='pending' AND id IN
        (SELECT attention_id FROM character_goal_step WHERE goal_id=?)""",
        (identity,),
    )


def schedule(app, db, goal, task_id, *, due_at='', remaining=''):
    """同一目标至多一个待执行机会。先提交来源任务，再由调度器接力。"""
    now = app.proactive.clock()
    try:
        due = datetime.fromisoformat(due_at) if due_at else now + timedelta(days=1)
        if due.tzinfo is None or not now < due <= now + timedelta(days=30):
            raise ValueError
    except (ValueError, OverflowError):
        raise AttentionConflict('请提供未来30天内带时区的行动时间。') from None
    if (
        not app.config.proactive.enabled
        or not db.execute("SELECT enabled FROM proactive_method WHERE name='reflection'").fetchone()[0]
    ):
        raise AttentionConflict('主动行为或自主思考已关闭，未登记行动。')
    if goal['workspace_key'] != workspace_key(app):
        raise AttentionConflict('工作区已更换，不能自动继续原目标。')
    if db.execute("SELECT count(*) FROM character_goal WHERE status='active'").fetchone()[0] > 8:
        raise AttentionConflict('同时推进的目标已满，请先评估现有目标。')
    due = max(due, now + timedelta(hours=1))
    _retire(db, goal['id'])
    identity = app.proactive.offer(
        key='pursuit:' + uuid4().hex,
        method='reflection',
        goal=remaining or goal['next_action'],
        basis='自主目标 · ' + goal['title'],
        refs=[],
        due_at=due.isoformat(),
        expires_at=(due + timedelta(days=7)).isoformat(),
    )
    db.execute(
        "INSERT INTO character_goal_step VALUES(?,?,?,?)", (identity, goal['id'], goal['revision'], task_id)
    )
    return identity


def execute(app, task_id: str, name: str, **args) -> dict:
    if name == 'character_goal_list':
        return page(app, task_id=task_id, **args)
    with app.store.transaction() as db:
        app.store.check_privacy(db, task_id)
        policy = app._humanization.task_policy(task_id)
        if policy != 'cloud_allowed' and app.config.llm.is_cloud:
            raise AttentionConflict('来源仅限本地处理。')
        if db.execute("SELECT 1 FROM work_checkpoint WHERE source_task=?", (task_id,)).fetchone():
            raise AttentionConflict('本轮已登记跨阶段工作，请在下一阶段评估目标。')
        return _save(app, db, task_id, policy, name, **args)


def _save(app, db, task_id, policy, name, *, id='', revision=None, due_at='', **fields):
    now = app.proactive.clock().isoformat()
    mode = fields.pop('completion_kind', '')
    if mode and fields.get('status') != 'completed':
        raise AttentionConflict('仅完成目标时可给出成果类型。')
    if any(not v.strip() for v in fields.values()):
        raise AttentionConflict('目标内容不能为空。')
    fields = {k: v.strip() for k, v in fields.items()}
    if name == 'character_goal_create':
        data = dict(
            id=uuid4().hex,
            source_task=task_id,
            created_at=now,
            workspace_key=workspace_key(app),
            revision=0,
            topic_id=None,
            status='active',
            user_paused=0,
            progress='',
            decision_reason='',
        )
        if fields.get('topic_id'):
            topic = db.execute(
                """SELECT * FROM interest_topic WHERE id=? AND status='active'
                AND origin='character'""",
                (fields['topic_id'],),
            ).fetchone()
            if not topic or (topic['use_policy'] != 'cloud_allowed' and not app._interaction.allow_restricted):
                raise AttentionConflict('只能关联当前角色可用的活跃兴趣。')
            if topic['use_policy'] != 'cloud_allowed':
                policy = 'local_only'
            # 由目标接手后续行动，避免与原主题续想同时到期。
            db.execute(
                "UPDATE attention SET status='ended' WHERE id=? AND status='pending'", (topic['attention_id'],)
            )
    else:
        old = db.execute("SELECT * FROM character_goal WHERE id=? AND revision=?", (id, revision)).fetchone()
        if (
            not old
            or old['status'] in ('completed', 'abandoned')
            or (old['use_policy'] != 'cloud_allowed' and not app._interaction.allow_restricted)
        ):
            raise AttentionConflict('目标已结束或版本已变化，请重新查阅。')
        if old['user_paused']:
            raise AttentionConflict('用户已暂停此目标，只能由用户在界面恢复。')
        if old['use_policy'] != 'cloud_allowed':
            policy = 'local_only'
        if name == 'character_goal_status':
            if fields['status'] == old['status'] or (due_at and fields['status'] != 'active'):
                raise AttentionConflict('目标状态未变化，或给非活跃目标安排了时间。')
            if fields['status'] == 'completed' and not fields.get('progress'):
                raise AttentionConflict('完成目标需要说明实际成果。')
        elif old['status'] != 'active':
            raise AttentionConflict('请先恢复目标。')
        data = dict(old)
    data.update(fields)
    data.update(last_task=task_id, revision=data['revision'] + 1, updated_at=now, use_policy=policy)
    if db.execute(
        """SELECT 1 FROM character_goal WHERE status IN ('active','paused')
            AND id<>:id AND (title=:title COLLATE NOCASE OR topic_id=:topic_id)""",
        data,
    ).fetchone():
        raise AttentionConflict('该主题或同名目标正在进行或已暂停，请查阅原目标。')
    db.execute(
        """INSERT INTO character_goal VALUES(:id,:topic_id,:source_task,:last_task,:title,:motivation,
        :success_criteria,:progress,:next_action,:decision_reason,:status,:user_paused,:revision,:created_at,
        :updated_at,:use_policy,:workspace_key) ON CONFLICT(id) DO UPDATE SET title=:title,motivation=:motivation,
        last_task=:last_task,success_criteria=:success_criteria,progress=:progress,next_action=:next_action,
        decision_reason=:decision_reason,status=:status,revision=:revision,updated_at=:updated_at,use_policy=:use_policy""",
        data,
    )
    result = {k: data[k] for k in ('id', 'revision', 'status')}
    if data['status'] == 'active':
        step = schedule(app, db, data, task_id, due_at=due_at)
        result['due_at'] = db.execute('SELECT due_at FROM attention WHERE id=?', (step,)).fetchone()[0]
    else:
        _retire(db, data['id'])
        if data['status'] == 'completed':
            from .portfolio import completion
            result['completion'] = completion(db, data['id'], task_id, mode, directory(data['id']))
    return result


def control(app, *, id: str, revision: int, status: str, command_id: str) -> dict:
    """用户暂停优先于模型。旧任务即使仍在等待模型返回，也不能继续发起操作。"""
    if status not in ('active', 'paused', 'abandoned') or type(revision) is not int:
        raise ValueError('Invalid goal action')
    key = 'pursuit_control:' + command_id
    result = dict(id=id, revision=revision + 1, status=status)
    with app.store.transaction() as db:
        app.store.check_privacy(db)
        old = db.execute('SELECT value FROM proactive_meta WHERE key=?', (key,)).fetchone()
        if old:
            if old[0] != canonical(result):
                raise AttentionConflict('重复的操作编号。')
            return result
        row = db.execute("SELECT * FROM character_goal WHERE id=? AND revision=?", (id, revision)).fetchone()
        if not row or row['status'] not in ('active', 'paused') or status == row['status']:
            raise AttentionConflict('请刷新目标后再操作。')
        reason = {'paused': '用户暂停', 'active': '用户恢复', 'abandoned': '用户结束'}[status]
        db.execute(
            """UPDATE character_goal SET status=?,revision=revision+1,user_paused=?,last_task=NULL,
            decision_reason=?,updated_at=? WHERE id=?""",
            (status, int(status == 'paused'), reason, app.proactive.clock().isoformat(), id),
        )
        if status == 'active':
            schedule(
                app,
                db,
                {**dict(row), **result},
                None,
                due_at=(app.proactive.clock() + timedelta(hours=1)).isoformat(),
            )
        else:
            _retire(db, id)
        db.execute("INSERT INTO proactive_meta VALUES(?,?)", (key, canonical(result)))
    return result


def current(db, task_id):
    return db.execute(
        """SELECT g.*,s.revision AS scheduled_revision,a.status AS run_status
        FROM attention_run r JOIN character_goal_step s USING(attention_id)
        JOIN character_goal g ON g.id=s.goal_id JOIN attention a ON a.id=s.attention_id
        WHERE r.task_id=?""",
        (task_id,),
    ).fetchone()


def valid(app, db, item):
    row = db.execute(
        """SELECT g.*,s.revision AS scheduled_revision FROM character_goal_step s
        JOIN character_goal g ON g.id=s.goal_id WHERE s.attention_id=?""",
        (item['id'],),
    ).fetchone()
    if not row or not app.config.proactive.enabled or row['workspace_key'] != workspace_key(app):
        return False
    if row['use_policy'] != 'cloud_allowed' and app.config.llm.is_cloud:
        return False
    # 本轮自行评估后允许收尾。其他轮次改期、用户暂停或结束立即使旧任务失效。
    if item['status'] in ('running', 'done') and item['task_id'] and row['last_task'] == item['task_id']:
        return True
    return row['status'] == 'active' and row['revision'] == row['scheduled_revision']


def basis(db, attention_id, work_basis=''):
    import json

    goal = dict(
        db.execute(
            """SELECT g.id,g.revision,g.title,g.motivation,g.success_criteria,g.progress,
        g.next_action,g.decision_reason,g.topic_id,g.use_policy FROM character_goal_step s
        JOIN character_goal g ON g.id=s.goal_id WHERE s.attention_id=?""",
            (attention_id,),
        ).fetchone()
    )
    policy = goal.pop('use_policy')
    data = json.loads(work_basis) if work_basis else {}
    data.update(character_goal=goal, grants_permission=False, creation_dir=directory(goal['id']))
    if len(canonical(data).encode()) > 8192:
        data['character_goal'] = {k: goal[k] for k in ('id', 'revision', 'title')}
        data['read_goal_first'] = True
    if len(canonical(data).encode()) > 8192:
        work = data['work']
        data['work'] = {k: work[k] for k in ('origin', 'completed_stage', 'criteria', 'progress')}
        data['work'].update(
            read_original_first=True, read_amended_stages=list(range(2, work['completed_stage'] + 1))
        )
    if not work_basis and len(canonical(data).encode()) <= 8100:
        # 跨独立行动仅传递实际回执目录。长任务另有 work_history，文件当前内容需重新读取。
        rows = db.execute(
            """SELECT json_extract(a.result,'$.tool_name') AS tool,
            json_extract(a.result,'$.success') AS success, json_extract(a.result,'$.outcome') AS outcome,
            json_extract(a.result,'$.output.path') AS path FROM character_goal_step s
            JOIN attention_run r USING(attention_id) JOIN task t ON t.id=r.task_id JOIN attempt a ON a.task_id=t.id
            WHERE s.goal_id=? AND t.use_policy='cloud_allowed' AND t.scrubbed=0 AND a.result IS NOT NULL
            AND json_extract(a.result,'$.tool_name') NOT LIKE 'character_goal_%'
            ORDER BY t.created_at DESC,a.step_index DESC LIMIT 5""",
            (goal['id'],),
        )
        data['previous_receipts'] = []
        for row in rows:
            receipt = dict(row)
            if not isinstance(receipt['path'], str) or not receipt['path'].startswith(data['creation_dir']):
                receipt.pop('path')
            data['previous_receipts'].append(receipt)
            if len(canonical(data).encode()) > 8192:
                data['previous_receipts'].pop()
                break
    if len(canonical(data).encode()) > 8192:
        raise AttentionConflict('目标资料超出允许的上下文大小。')
    return canonical(data), policy


def directory(identity):
    return '角色创作/' + identity[:12] + '/'


def check_action(db, context, call, *, auto_edit: bool, enabled: bool, active_workspace: str) -> None:
    """是否属于自主目标由宿主还原。每次写入仍复核当前版本、执行状态和目录。"""
    from deskpal.agent.capabilities import WORKSPACE_EDITS, GOAL_TOOLS
    from deskpal.workflow.execution import ActionDenied

    if call.name in GOAL_TOOLS:
        if call.name == 'topic_save' and call.arguments.get('due_at'):
            raise ActionDenied('自主目标中只保存兴趣，不另行排期。')
        return
    if call.name in ('attention_schedule', 'attention_update', 'attention_end'):
        raise ActionDenied('自主目标通过目标工具安排下一步，不另建跟进。')
    if call.name not in WORKSPACE_EDITS or not auto_edit:
        raise ActionDenied('自主工作没有该操作的自动权限，可以暂停目标。')
    goal = current(db, context.task_id)
    if (
        not goal or goal['id'] != context.goal_id
        or goal['status'] != 'active'
        or goal['revision'] != context.goal_revision
        or goal['run_status'] != 'running'
        or not enabled or goal['workspace_key'] != active_workspace
    ):
        raise ActionDenied('自主目标已变化，本次未执行。')
    fields = {'document_move': ('source', 'destination'), 'document_copy': ('destination',)}.get(
        call.name, ('path',)
    )
    prefix = directory(context.goal_id)
    for key in fields:
        value = call.arguments.get(key)
        if not isinstance(value, str) or not value.replace('\\', '/').startswith(prefix):
            raise ActionDenied('自主创作只可修改 ' + prefix + ' 目录内的文件。')
