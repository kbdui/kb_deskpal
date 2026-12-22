"""明确桌面委托的空闲续办，与自主思考、回访和通知预算分开。"""
from datetime import timedelta
from typing import Any

from deskpal.proactive.continuation import ready
from . import resources


def dispatch(coordinator: Any, now) -> bool:
    app = coordinator.app
    if app._closing or app._cleanup_pending or not app.config.llm.ready:
        return False
    with app._dispatcher.control(), app.store.transaction() as db:
        state = app._dispatcher.diagnostics()
        if state['active_task_id'] or state['pending_operations'] or state['internal_active']:
            return False
        if db.execute("""SELECT 1 FROM submission WHERE status='Queued' LIMIT 1""").fetchone():
            return False
        # 一次仅启动一个阶段。关机后不会补发整批，也不会跳过前一阶段。
        recent = db.execute("""SELECT count(*) FROM attention_run r JOIN attention a ON a.id=r.attention_id
            JOIN task t ON t.id=r.task_id WHERE a.method='work' AND t.created_at>=?""",
            ((now - timedelta(days=1)).isoformat(),)).fetchone()[0]
        if recent >= 24:
            return False
        rows = db.execute("""SELECT a.* FROM attention a JOIN work_stage s ON a.id=s.attention_id
            JOIN work_checkpoint c ON c.attention_id=a.id JOIN task t ON t.id=c.source_task
            WHERE a.method='work' AND a.status='pending' AND a.due_at<=?
            AND t.status IN ('Completed','Failed','Cancelled','Uncertain','NeedsReview')
            ORDER BY a.due_at,a.id LIMIT 16""", (now.isoformat(),)).fetchall()
        for row in rows:
            item = dict(row)
            work = resources.work_for(db, row['id'])
            if not ready(db, row['id']):
                continue
            if not work or work['origin'] != 'desktop' or not coordinator.valid(item) or not resources.live(db, work, app):
                db.execute("UPDATE attention SET status='invalidated' WHERE id=?", (row['id'],))
                continue
            if coordinator._submit_followup(db, item, '', 'cloud_allowed', 'work'):
                return True
    return False
