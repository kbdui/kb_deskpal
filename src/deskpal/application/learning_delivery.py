"""跨库学习投递。保留旧 outbox 的原子提交，逐项确认，恢复时跳过已送达项。"""
from typing import Any
import json
import sqlite3

from deskpal.companion.errors import CompanionRevisionConflict, CompanionStorageError
from deskpal.proactive.coordinator import AttentionCapacityReached
from deskpal.proactive import management
from deskpal.workflow.models import WorkflowBlocked


def deliver(learning: Any, row: dict[str, Any]) -> None:
    app, store = learning.app, learning.store
    body = json.loads(row['payload'])
    changes = body.pop('memory_changes', {})
    forgotten = body.pop('forgotten', [])
    progress = body.pop('_delivery', {})
    job, task = row['job_id'], row['task_id']
    learning._settle_memory_changes(task, changes, forgotten)
    followups = body.pop('followups', [])
    edits = body.pop('attention_changes', [])
    edit_sources = body.pop('attention_sources', [])
    effects = []
    if body['habits'] or body['emotion'] is not None:
        # 习惯与情绪修改同一个带版本的角色对象，共享一次角色事务。
        refs = [ref for item in body['habits'] + ([body['emotion']] if body['emotion'] else [])
                for ref in item['host_refs']]
        effects.append(('role', refs, lambda: app.core.companion_runtime.apply_learning('learning:' + job, **body)))
    for i, edit in enumerate(edits):
        refs = edit_sources[i] if i < len(edit_sources) else json.loads(row['refs'])
        effects.append((f'change:{i}', refs, lambda edit=edit, i=i: management.change(
            app.proactive, task, user=False, memory_changes=changes, receipt=job + ':' + str(i), **edit)))
    for i, followup in enumerate(followups):
        effects.append((f'followup:{i}', followup['refs'], lambda followup=followup, i=i:
            app.proactive.schedule_followup('learning:' + job + ':' + str(i), **followup)))
    try:
        with app._privacy.publication(row['privacy_epoch']):
            if (not row['conversation_id'].startswith('single:') and
                    app._conversations.context_epoch(row['conversation_id']) != row['conversation_epoch']):
                raise WorkflowBlocked('Learning conversation changed')
            for name, refs, send in effects:
                prior = progress.get(name, {})
                if prior.get('status') in ('applied', 'invalidated'):
                    continue
                attempts = prior.get('attempts', 0) + 1
                failure = ''
                try:
                    learning._source_valid(refs)
                    send()
                    state = 'applied'
                except (AttentionCapacityReached, OSError, sqlite3.OperationalError, CompanionStorageError) as error:
                    failure = type(error).__name__
                    state = 'pending' if attempts < 3 else 'invalidated'
                except (WorkflowBlocked, ValueError, CompanionRevisionConflict) as error:
                    failure = type(error).__name__
                    state = 'invalidated'
                    if name.startswith('change:'):
                        app.store.record_event('attention_change_skipped', task,
                                               {'attention_id': edits[int(name.split(':')[1])]['id']})
                progress[name] = {'status': state, 'attempts': attempts}
                if failure:
                    progress[name]['error_type'] = failure
                store.delivery_progress(job, progress)
    except WorkflowBlocked:
        store.ack(job, valid=False)
        return
    if not any(entry['status'] == 'pending' for entry in progress.values()):
        store.ack(job, valid=all(entry['status'] == 'applied' for entry in progress.values()))
