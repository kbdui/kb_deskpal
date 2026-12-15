"""长任务的下一阶段只继承进度和真实来源，不复制工具调用或授权。"""
from typing import Any

from deskpal.workflow.models import WorkflowBlocked


def checkpoint(app: Any, task_id: str, progress: str, remaining: str) -> dict:
    if not app.config.proactive.enabled or not app.notification_policy.allowed('chat'):
        raise ValueError('主动跟进已关闭，无法登记续办。')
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
        if stage > 4 or app.journal.rejected_authorizations(task_id):
            raise ValueError('已达到续办上限或有操作被拒绝，请先告诉用户当前进展。')
        steps = []
        attempts = app.journal.attempts(task_id)
        for index, step in enumerate(attempts):
            if index == len(attempts) - 1 and step.status == 'Started':
                continue  # 当前登记本身尚在执行。
            if step.result is None or step.result.outcome != 'known':
                raise WorkflowBlocked('存在待核实操作，不能自动续办。')
            steps.append(step.result.tool_name + ('成功' if step.result.success else '失败'))
        reason = f'第{stage}次续办。上一阶段进展（需核对）{progress}。实际回执：{"、".join(steps) or "无"}。仅处理剩余部分，不重复已完成操作，权限重新判断。'
        identity = app.proactive.schedule(task_id, remaining, reason, app.proactive.clock().isoformat())
        db.execute('INSERT INTO work_checkpoint VALUES(?,?,?,?)', (identity, task_id, root, stage))
        due = db.execute('SELECT due_at FROM attention WHERE id=?', (identity,)).fetchone()[0]
        return dict(id=identity, stage=stage, due_at=due, status='scheduled_after_completion')


def ready(db, attention_id: str) -> bool:
    row = db.execute("""SELECT t.status,t.scrubbed,t.cancel_requested FROM work_checkpoint c
        JOIN task t ON c.source_task=t.id WHERE c.attention_id=?""", (attention_id,)).fetchone()
    if not row:
        return True
    if row[1] or row[2] or row[0] in ('Failed','Cancelled','Uncertain','NeedsReview'):
        db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (attention_id,))
        return False
    return row[0] == 'Completed'
