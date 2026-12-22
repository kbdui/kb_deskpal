"""调度按计划时刻推进，执行记录独立保留。"""
from datetime import datetime, timedelta
import json
import sqlite3
from typing import TYPE_CHECKING

from deskpal.agent.capabilities import READ_ONLY_TOOLS

if TYPE_CHECKING:
    from .coordinator import ProactiveCoordinator


def settle_runs(self: "ProactiveCoordinator", db: sqlite3.Connection, now: datetime, *, work_only: bool = False) -> None:
    rows = db.execute("""SELECT a.id,a.task_id,a.attempts,a.repeat_hours,t.status,t.result,t.cancel_requested,
        t.scrubbed,coalesce(r.scheduled_at,a.due_at) AS scheduled_at
        FROM attention a JOIN task t ON t.id=a.task_id LEFT JOIN attention_run r ON r.task_id=t.id
        WHERE (a.status='running' OR (a.status='blocked' AND
            (t.status IN ('Completed','Failed','Cancelled') OR (t.status='Uncertain' AND
            (SELECT json_extract(data,'$.verdict') FROM audit_outbox WHERE task_id=t.id
             AND event='uncertain_reviewed' ORDER BY sequence DESC LIMIT 1) IN ('occurred','not_occurred')))))
        AND t.status IN ('Completed','Cancelled','Failed','NeedsReview','Uncertain')
        AND (NOT ? OR a.method='work')
        ORDER BY t.updated_at LIMIT 32""", (work_only,)).fetchall()
    for row in rows:
        task_id, status = row['task_id'], row['status']
        db.execute("UPDATE attention_run SET settled_at=?,outcome=? WHERE task_id=?",
                   (now.isoformat(), status, task_id))
        result = json.loads(row['result'] or '{}')
        failure = isinstance(result, dict) and (result.get('retryable_model_failure') is True
            or result.get('failure_code') == 'planning_output_invalid')
        interruption = {'NeedsReview': 'task_recovery_review_required', 'Cancelled': 'proactive_shutdown_interrupted'}.get(status)
        interrupted = interruption is not None and db.execute(
            'SELECT 1 FROM audit_outbox WHERE task_id=? AND event=?', (task_id, interruption)).fetchone() is not None
        if not row['scrubbed'] and row['attempts'] < 3 and (
                (status == 'Failed' and failure and not row['cancel_requested']) or interrupted):
            attempts = self.app.journal.attempts(task_id)
            if all(step.status in {'Succeeded', 'Failed'} and step.result is not None
                   and step.result.outcome == 'known' and step.result.tool_name in READ_ONLY_TOOLS for step in attempts):
                due = now + timedelta(seconds=self.MIN_INTERVAL)
                db.execute("UPDATE attention SET status='pending',due_at=? WHERE id=?", (due.isoformat(), row['id']))
                self.store.record_event('proactive_retry_scheduled', task_id, {'attention_id': row['id'], 'due_at': due.isoformat()})
                continue
        if row['scrubbed']:
            next_status = 'invalidated'
        elif row['repeat_hours'] is not None:
            # 核实只解除后续周期的阻塞；未知结果绝不自动重放。
            if status == 'Uncertain':
                verdict = db.execute("""SELECT json_extract(data,'$.verdict') FROM audit_outbox
                    WHERE task_id=? AND event='uncertain_reviewed' ORDER BY sequence DESC LIMIT 1""", (task_id,)).fetchone()
                if not verdict or verdict[0] not in ('occurred', 'not_occurred'):
                    db.execute("UPDATE attention SET status='blocked' WHERE id=?", (row['id'],))
                    continue
            if status == 'NeedsReview' and not interrupted:
                db.execute("UPDATE attention SET status='blocked' WHERE id=?", (row['id'],))
                continue
            anchor = datetime.fromisoformat(row['scheduled_at'])
            interval = timedelta(hours=row['repeat_hours'])
            due = anchor + max(1, (now - anchor) // interval + 1) * interval
            db.execute("""UPDATE attention SET status='pending',due_at=?,expires_at=?,task_id=NULL,attempts=0 WHERE id=?""",
                (due.isoformat(), (due + timedelta(days=1)).isoformat(), row['id']))
            self.store.record_event('proactive_next_cycle_scheduled', task_id, {'attention_id': row['id'], 'due_at': due.isoformat()})
            continue
        else:
            next_status = 'done'
        db.execute('UPDATE attention SET status=? WHERE id=?', (next_status, row['id']))
