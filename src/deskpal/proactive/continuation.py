"""登记交接，不复制工具调用或授权。桌面委托和自发行动使用不同的调度预算。"""
from datetime import timedelta
from typing import Any

from deskpal.agent.capabilities import DESKTOP_USER
from deskpal.work import resources
from . import pursuits
from deskpal.workflow.models import WorkflowBlocked


def checkpoint(app: Any, task_id: str, progress: str, remaining: str, *,
               criteria: str = '', topic_id: str = '') -> dict:
    if not progress.strip() or not remaining.strip():
        raise ValueError('请分别记录已有进展和下一步。')
    with app.store.transaction() as db:
        app.store.check_privacy(db, task_id)
        existing = db.execute('SELECT * FROM work_checkpoint WHERE source_task=?', (task_id,)).fetchone()
        if existing:
            raise ValueError('本轮已登记续办，不重复登记。')
        previous = db.execute("""SELECT c.root_task,c.stage FROM work_checkpoint c JOIN attention_run r
            ON r.attention_id=c.attention_id WHERE r.task_id=?""", (task_id,)).fetchone()
        root, stage = (previous[0], previous[1] + 1) if previous else (task_id, 1)
        work = resources.current(db, app, task_id)
        if previous and not work:
            raise ValueError('旧版交接没有可核对的资料，请从原会话重新委托。')
        source = app.journal.origin(root)
        origin = (work['origin'] if work else 'desktop' if source == dict(kind='user', basis=DESKTOP_USER)
                  else 'user' if source['kind'] == 'user' else 'character')
        desktop = origin == 'desktop'
        goal = pursuits.current(db, task_id)
        if goal:
            if (goal['status']!='active' or goal['revision'] != goal['scheduled_revision']
                    or (topic_id and topic_id!=goal['topic_id'])):
                raise ValueError('自主目标已变化或已登记下一步。')
            criteria = goal['success_criteria']
            topic_id = goal['topic_id'] or ''
        if not desktop and not goal and (not app.config.proactive.enabled or not app.notification_policy.allowed('chat')):
            raise ValueError('主动跟进已关闭，无法登记续办。')
        if not db.execute("""SELECT 1 FROM task t JOIN turn_ref r ON r.task_id=t.id JOIN conversation c
                ON c.id=r.conversation_id AND c.context_epoch=r.epoch WHERE t.id=? AND t.use_policy='cloud_allowed'
                AND t.scrubbed=0 AND c.deleted_at IS NULL AND c.archived_at IS NULL""", (task_id,)).fetchone():
            raise ValueError('续办需要有效的原会话和可处理的来源。')
        if stage > (8 if desktop else 4) or app.journal.rejected_authorizations(task_id):
            raise ValueError('已达到续办上限或有操作被拒绝，请先告诉用户当前进展。')
        if topic_id and not db.execute("""SELECT 1 FROM interest_topic WHERE id=? AND status='active'
                AND use_policy='cloud_allowed'""", (topic_id,)).fetchone():
            raise ValueError('关联主题已失效，请先重新核对。')
        if work and topic_id and topic_id != work['topic_id']:
            raise ValueError('续办不能改换关联主题。')
        steps = []
        attempts = app.journal.attempts(task_id)
        for index, step in enumerate(attempts):
            if index == len(attempts) - 1 and step.status == 'Started':
                continue  # 当前登记本身尚在执行。
            if step.result is None or step.result.outcome != 'known':
                raise WorkflowBlocked('存在待核实操作，不能自动续办。')
            steps.append(step.result.tool_name + ('成功' if step.result.success else '失败'))
        reason = f'第{stage}阶段进展（需核对）{progress}。已记录 {len(steps)} 项执行结果。'
        now = app.proactive.clock()
        if desktop:
            turn = app._humanization.turn(root)
            identity = app.proactive.offer(key='work:' + task_id, method='work', goal=remaining,
                basis=reason, refs=[dict(kind='dialogue_turn', id=root + ':user', revision=turn['sequence'])],
                due_at=(now + timedelta(seconds=60)).isoformat(), expires_at=(now + timedelta(days=6)).isoformat())
        elif goal:
            identity = pursuits.schedule(app,db,goal,task_id,
                due_at=(now+timedelta(hours=1)).isoformat(), remaining=remaining)
        else:
            identity = app.proactive.schedule(task_id, remaining, reason, now.isoformat())
        if not work:
            db.execute('INSERT INTO work_item VALUES(?,?,?,?,?)',
                (root, origin, criteria.strip() or '按原始要求核对交付物与真实结果', resources.workspace_key(app), topic_id or None))
        db.execute('INSERT INTO work_checkpoint VALUES(?,?,?,?)', (identity, task_id, root, stage))
        db.execute('INSERT INTO work_stage VALUES(?,?,?,?)', (identity, root, stage, progress))
        resources.capture(db, identity, task_id)
        due = db.execute('SELECT due_at FROM attention WHERE id=?', (identity,)).fetchone()[0]
        return dict(id=identity, stage=stage, due_at=due, status='scheduled_after_completion',
                    criteria=work['criteria'] if work else criteria.strip() or '按原始要求核对交付物与真实结果',
                    source=origin)


def ready(db, attention_id: str) -> bool:
    row = db.execute("""SELECT t.status,t.scrubbed,t.cancel_requested FROM work_checkpoint c
        JOIN task t ON c.source_task=t.id WHERE c.attention_id=?""", (attention_id,)).fetchone()
    if not row:
        return True
    if row[1] or row[2] or row[0] in ('Failed','Cancelled','Uncertain','NeedsReview'):
        db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (attention_id,))
        return False
    return row[0] == 'Completed'
