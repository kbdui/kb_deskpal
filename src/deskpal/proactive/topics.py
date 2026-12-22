"""按档案记录持续主题。主题是思考材料，不能直接授予权限或变更用户目标。"""
from typing import Any
from uuid import uuid4

from deskpal.workflow.store import canonical


def page(app: Any, status: str = 'active', offset: int = 0, *, limit: int = 5, task_id: str = '') -> dict:
    with app.store.read_connection() as db:
        app.store.check_privacy(db)
        rows = db.execute("""SELECT i.id,i.origin,i.title,i.understanding,i.progress,i.question,i.motivation,
            i.next_action,i.status,i.revision,i.updated_at,i.use_policy,a.due_at AS next_review
            FROM interest_topic i LEFT JOIN attention a ON a.id=i.attention_id AND a.status='pending'
            WHERE i.status=? AND (i.use_policy='cloud_allowed' OR ?)
            ORDER BY i.updated_at DESC,i.id LIMIT ? OFFSET ?""",
            (status, app._interaction.allow_restricted, limit+1, offset)).fetchall()
        items = [dict(r) for r in rows[:limit]]
        if task_id and any(row['use_policy'] == 'local_only' for row in items):
            app._humanization.tighten_policy(task_id, observed=True)
        for row in items:
            row.pop('use_policy')
        return dict(items=items, next_offset=offset+limit if len(rows)>limit else None)


def save(app: Any, task_id: str, *, id: str = '', revision: int | None = None,
         due_at: str = '', user_quote: str = '', **fields: str) -> dict:
    policy = app._humanization.task_policy(task_id)
    with app.store.transaction() as db:
        app.store.check_privacy(db, task_id)
        previous = db.execute('SELECT * FROM interest_topic WHERE id=?', (id,)).fetchone() if id else None
        if (id and (not previous or previous['revision'] != revision or
                    (previous['use_policy'] != 'cloud_allowed' and not app._interaction.allow_restricted))
                or not id and revision is not None):
            raise ValueError('请重新读取主题和当前版本。')
        if previous and ('origin' in fields and fields['origin'] != previous['origin'] or previous['status']=='ended'):
            raise ValueError('不能改变主题归属或改写已结束的主题。')
        data = dict(previous) if previous else dict(id=uuid4().hex, source_task=task_id, status='active',
            progress='', understanding='', question='', next_action='', revision=0, attention_id=None)
        data.update(fields)
        if not all(data.get(key, '').strip() for key in ('title', 'motivation', 'origin')):
            raise ValueError('缺少主题名称、动机或归属。')
        if data['origin']=='user' and (not previous or any(key in fields for key in ('title','status','motivation'))):
            if (app.journal.origin(task_id)['kind'] != 'user' or not user_quote.strip() or not db.execute(
                    """SELECT 1 FROM task WHERE id=? AND instr(request,?)>0 AND scrubbed=0
                    UNION ALL SELECT 1 FROM task_amendment WHERE task_id=? AND instr(content,?)>0""",
                    (task_id, user_quote, task_id, user_quote)).fetchone()):
                raise ValueError('变更用户委托需要本轮用户明确原话。')
        if db.execute("""SELECT 1 FROM interest_topic WHERE title=? AND origin=? AND id<>? AND status!='ended'""",
                      (data['title'], data['origin'], id)).fetchone():
            raise ValueError('同名主题已存在，请查询后更新。')
        if data['status'] == 'active' and (not previous or previous['status'] != 'active'):
            if db.execute("SELECT count(*) FROM interest_topic WHERE status='active'").fetchone()[0] >= 32:
                raise ValueError('活跃主题已满，请先整理。')
        if previous and previous['use_policy'] != 'cloud_allowed':
            app._humanization.tighten_policy(task_id, observed=True)
            policy = 'local_only'
        data.update(revision=data['revision']+1, updated_at=app.proactive.clock().isoformat(), use_policy=policy)
        if data['attention_id'] and (due_at or data['status'] != 'active' or 'next_action' in fields):
            db.execute("UPDATE attention SET status='ended' WHERE id=? AND status='pending' AND repeat_hours IS NULL",
                       (data['attention_id'],))
            data['attention_id'] = None
        if due_at:
            if db.execute("""SELECT 1 FROM character_goal WHERE topic_id=?
                    AND status IN ('active','paused')""",(data['id'],)).fetchone():
                raise ValueError('已有自主目标负责该主题的行动，请勿另排续想。')
            if policy == 'local_only' and app.config.llm.is_cloud:
                raise ValueError('此主题仅限本地处理。')
            if data['status'] != 'active' or not data['next_action'].strip() or not app.config.proactive.enabled:
                raise ValueError('续想需要活跃主题、下一步和已开启的主动行为。')
            data['attention_id'] = app.proactive.schedule(task_id, data['next_action'],
                f"延续主题 {data['title']}（{data['id']}），先用 topic_list 核对最新进展。", due_at, mode='reflection')
        db.execute("""INSERT INTO interest_topic VALUES(:id,:source_task,:origin,:title,:understanding,:progress,
            :question,:motivation,:next_action,:status,:revision,:updated_at,:use_policy,:attention_id)
            ON CONFLICT(id) DO UPDATE SET title=:title,understanding=:understanding,progress=:progress,
            question=:question,motivation=:motivation,next_action=:next_action,status=:status,revision=:revision,
            updated_at=:updated_at,use_policy=:use_policy,attention_id=:attention_id""", data)
        return {key:data[key] for key in ('id','revision','status','attention_id')}


def related(store: Any, request: str) -> list[dict]:
    """普通对话只提示相关主题。主题不替代原会话上下文或实际任务依据。"""
    from deskpal.memory.retrieval import _lexical
    with store.read_connection() as db:
        rows = db.execute("""SELECT id,revision,title,origin,question,understanding
            FROM interest_topic WHERE status='active' AND use_policy='cloud_allowed'
            ORDER BY updated_at DESC,id LIMIT 32""").fetchall()
    def relevance(row):
        if row['title'].casefold() in request.casefold():
            return 1.0
        return _lexical(request, row['title'] + ' ' + row['question'])
    ranked = sorted(((relevance(r), dict(r)) for r in rows), key=lambda pair: -pair[0])
    return [row for score, row in ranked if score >= .35 and len(canonical(row).encode()) <= 1600][:2]


def reflection_basis(app: Any) -> tuple[str, str]:
    data = dict(purpose='reflection', opportunity='free', reason='低频自主思考机会，不是用户请求', topics=[])
    # 自由思考在发送前沿用云端许可。受限主题仅通过本地模型的显式查询读取。
    with app.store.transaction() as db:
        rows = db.execute("""SELECT i.id,title,revision,origin,motivation,understanding,progress,question,next_action
            FROM interest_topic i LEFT JOIN topic_visit v ON v.topic_id=i.id
            WHERE status='active' AND use_policy='cloud_allowed'
            ORDER BY v.visited_at ASC,i.updated_at DESC,i.id LIMIT 32""").fetchall()
        for row in rows:
            topic = dict(row)
            if len(canonical(topic).encode()) > 4000:
                topic = {key: row[key] for key in ('id','title','revision','origin','question')}
            if len(canonical([*data['topics'], topic]).encode()) <= 6800:
                data['topics'].append(topic)
                db.execute("INSERT OR REPLACE INTO topic_visit VALUES(?,?)", (row['id'], app.proactive.clock().isoformat()))
                if len(data['topics']) == 3:
                    break
        # 轮流展示未结束的目标。用户暂停的目标不交给模型自行恢复。
        cursor = app.proactive._meta('goal_visit_cursor')
        goals = db.execute("""SELECT g.id,g.title,g.revision,g.status,g.next_action,
            (SELECT a.due_at FROM character_goal_step s JOIN attention a ON a.id=s.attention_id
             WHERE s.goal_id=g.id AND a.status='pending') AS due_at
            FROM character_goal g WHERE g.status IN ('active','paused') AND NOT user_paused
            AND use_policy='cloud_allowed' ORDER BY g.id<=?,g.id LIMIT 3""",(cursor,)).fetchall()
        if goals:
            app.proactive._meta('goal_visit_cursor',goals[-1]['id'])
            data['character_goals'] = []
            for goal in goals:
                data['character_goals'].append(dict(goal))
                if len(canonical(data).encode())>7900:
                    data['character_goals'][-1] = {k:goal[k] for k in ('id','status','revision')}
    return canonical(data), 'cloud_allowed'
