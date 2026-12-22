"""Read-only desktop view of scheduled attention and actual proactive outcomes."""

from datetime import datetime
import json
import sqlite3
from typing import TYPE_CHECKING, Any

from deskpal.response.failures import failure_reason

if TYPE_CHECKING:
    from deskpal.application.service import ApplicationService


_RECENT_LIMIT = 100
_ACTIVE_TASKS = ('Created', 'Planning', 'Running', 'Waiting', 'AwaitingInput', 'Paused')
_ACTIVE = frozenset({'pending', 'running', 'paused', 'blocked'})
_TASK_STATUS = {
    'Created': 'pending', 'Planning': 'running', 'Running': 'running',
    'Waiting': 'paused', 'AwaitingInput': 'paused', 'Paused': 'paused',
    'Completed': 'done', 'Failed': 'failed', 'Cancelled': 'cancelled',
    'NeedsReview': 'needs_review', 'Uncertain': 'needs_review',
}
_AUDIT_REFLECTION = 'character_reflection_submitted'


def _conditions(app: 'ApplicationService', now: datetime, policy: dict[str, Any],
                methods: dict[str, bool]) -> dict[str, str]:
    if not app.config.proactive.enabled:
        return dict.fromkeys(('chat', 'reflection', 'review'), 'disabled')
    if not app.config.llm.ready:
        return dict.fromkeys(('chat', 'reflection', 'review'), 'model_unavailable')
    in_quiet = app.notification_policy.is_quiet(now, quiet=policy['quiet'])
    chat = 'paused' if policy['chat']['paused'] else 'quiet' if in_quiet else 'ready'
    return {'chat': chat, 'reflection': 'ready' if methods.get('reflection') else 'disabled',
            'review': 'ready' if app.config.memory.mode == 'automatic' and
            (methods.get('maintenance') or methods.get('fallback')) else 'disabled'}


def _base_rows(app: 'ApplicationService', tab: str, category: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, bool], str, int]:
    with app.store.read_connection() as db:
        app.store.check_privacy(db)
        epoch = int(db.execute('SELECT epoch FROM privacy_control WHERE id=1').fetchone()[0])
        attention = [dict(row) for row in db.execute("""SELECT a.id, a.method, a.status, a.due_at, a.expires_at, a.repeat_hours,
            a.created_at, substr(a.goal,1,160) AS title, t.id AS task_id, t.status AS task_status, t.updated_at
            ,s.number AS stage FROM attention a LEFT JOIN task t ON t.id=a.task_id
            LEFT JOIN work_stage s ON s.attention_id=a.id
            WHERE a.goal<>'' AND COALESCE(t.scrubbed,0)=0""")]
        slots = ','.join('?' for _ in _ACTIVE_TASKS)
        comparison = 'IN' if tab == 'pending' else 'NOT IN'
        standalone = [dict(row) for row in db.execute(f"""WITH activity AS (
            SELECT t.id AS task_id, t.created_at, t.updated_at,
            t.status AS task_status, substr(t.request,1,160) AS title,
            EXISTS(SELECT 1 FROM audit_outbox e WHERE e.task_id=t.id AND e.event=?) AS reflection
            FROM task t JOIN task_origin o ON o.task_id=t.id AND o.kind='proactive'
            WHERE t.scrubbed=0 AND t.status {comparison} ({slots})
              AND NOT EXISTS(SELECT 1 FROM attention a WHERE a.task_id=t.id)
            ) SELECT * FROM activity
              WHERE ?='all' OR (?='reflection' AND reflection) OR (?='chat' AND NOT reflection)
              ORDER BY updated_at DESC,task_id DESC LIMIT ?""",
            (_AUDIT_REFLECTION, *_ACTIVE_TASKS, category, category, category, _RECENT_LIMIT))]
        methods = {row[0]: bool(row[1]) for row in db.execute('SELECT name,enabled FROM proactive_method')}
        pending = db.execute("SELECT value FROM proactive_meta WHERE key='pending_review'").fetchone()
    return attention, standalone, methods, pending[0] if pending else '', epoch


def _attention_item(row: dict[str, Any], review: dict[str, Any] | None, now: str) -> dict[str, Any]:
    category = {'reflection': 'reflection', 'maintenance': 'review'}.get(row['method'], 'chat')
    if row.get('stage'):
        category = 'work'
    status = row['status']
    if status == 'pending' and row['repeat_hours'] is None and row['expires_at'] <= now:
        status = 'expired'
    if status in {'running', 'done', 'failed'}:
        if review:
            status = 'done' if review['status'] == 'completed' else review['status']
        elif row['task_status']:
            status = _TASK_STATUS[row['task_status']]
    title = '跟进已完成的操作' if row['method'] == 'opportunity' else row['title']
    return {'id': 'attention:' + row['id'], 'attention_id': row['id'], 'title': title,
            'category': category, 'status': status, 'due_at': row['due_at'] if status == 'pending' else None,
            'created_at': row['created_at'], 'updated_at': (review or {}).get('updated_at') or row['updated_at'],
            'task_id': row['task_id'], 'review_id': (review or {}).get('id'), 'adjustable': status == 'pending' and category != 'work',
            'repeat_hours': row['repeat_hours'],
            'stop_status': row['status'] if (category == 'work' and status == 'pending') or (
                row['repeat_hours'] is not None and row['status'] in {'pending','running','blocked'}) else None}


def _live_chat(db: sqlite3.Connection, task_id: str, side: str, revision: int | None = None) -> dict[str, Any] | None:
    row = db.execute("""SELECT r.conversation_id,r.task_id,i.body,r.sequence
        FROM turn_ref r JOIN conversation c ON c.id=r.conversation_id AND c.context_epoch=r.epoch
        JOIN conversation_item i ON i.task_id=r.task_id AND i.kind=?
        JOIN task t ON t.id=r.task_id
        WHERE r.task_id=? AND c.deleted_at IS NULL AND i.redacted_at IS NULL AND i.body<>'' AND t.scrubbed=0
          AND (? IS NULL OR r.sequence=?)""", (side + '_message', task_id, revision, revision)).fetchone()
    if row is None:
        return None
    return {'conversation_id': row['conversation_id'], 'task_id': row['task_id'], 'text': row['body'][:1000]}


def _source_chat(db: sqlite3.Connection, refs: str) -> dict[str, Any] | None:
    for ref in json.loads(refs):
        if ref.get('kind') != 'dialogue_turn':
            continue
        identity, _, side = ref['id'].rpartition(':')
        if side not in {'user', 'assistant'}:
            continue
        if db.execute("""SELECT 1 FROM dependency_version WHERE kind='dialogue_turn' AND object_id=?
            AND revision=? AND active=1""", (ref['id'], ref['revision'])).fetchone() is None:
            continue
        source = _live_chat(db, identity, side, ref['revision'])
        if source:
            return {key: source[key] for key in ('conversation_id', 'task_id')}
    return None


def _enrich(db: sqlite3.Connection, item: dict[str, Any], changed_reviews: set[str]) -> bool:
    if item.get('attention_id'):
        row = db.execute("""SELECT a.basis,a.refs,s.goal_id FROM attention a
            LEFT JOIN character_goal_step s ON s.attention_id=a.id WHERE a.id=? AND a.goal<>''""",
            (item['attention_id'],)).fetchone()
        if row is None:
            return False
        item.update(reason=row['basis'][:500], source=_source_chat(db, row['refs']))
        if row['goal_id']:
            item.update(pursuit_id=row['goal_id'], adjustable=False, stop_status=None)
        if item['category'] == 'work':
            details = db.execute("""SELECT w.origin,w.criteria,s.number,s.progress,i.title AS topic,
                (SELECT count(*) FROM work_resource r WHERE r.attention_id=s.attention_id AND r.kind='receipt') AS receipts
                FROM work_stage s JOIN work_item w USING(root_task)
                LEFT JOIN interest_topic i ON i.id=w.topic_id WHERE s.attention_id=?""", (item['attention_id'],)).fetchone()
            if not details:
                return False
            item.pop('reason', None)
            item.update(stage=details['number'] + 1, progress=details['progress'], criteria=details['criteria'],
                        topic=details['topic'], receipt_count=details['receipts'],
                        work_origin={'desktop':'桌面委托','user':'会话委托','character':'自主行动'}[details['origin']])
    elif item['category'] == 'reflection':
        item['reason'] = '空闲时探索角色自己关心的主题。'
    elif item['category'] == 'review':
        item['reason'] = '到了约定的复查时间，后台核对已有理解。'

    task_id = item.get('task_id')
    if task_id:
        task = db.execute("""SELECT status,error,CASE WHEN json_valid(result) THEN json_extract(result,'$.final_action') END AS action,
            CASE WHEN json_valid(result) THEN json_extract(result,'$.failure_detail') END AS detail,
            CASE WHEN json_valid(result) THEN json_extract(result,'$.failure_code') END AS failure_code
            FROM task WHERE id=? AND scrubbed=0""", (task_id,)).fetchone()
        if task is None:
            return False
        if task['status'] == 'Completed' and item['status'] == 'done':
            message = _live_chat(db, task_id, 'assistant')
            if message:
                item.update(status='message', message=message)
            elif task['action'] == 'quiet':
                item['status'] = 'quiet'
            elif task['action'] == 'answer':
                item['status'] = 'no_message'
        if task['status'] == 'Failed':
            item['failure_reason'] = failure_reason(dict(failure_code=task['failure_code'],
                failure_detail=json.loads(task['detail'] or '{}')), task['error'])
        if item['category'] == 'reflection':
            retry = db.execute("SELECT value FROM proactive_meta WHERE key='free_reflection_run'").fetchone()
            run = json.loads(retry[0]) if retry and retry[0] else {}
            if run.get('task_id') == task_id and run.get('retry_at'):
                item['retry_at'] = run['retry_at']
            reflection = db.execute("""SELECT s.items FROM context_snapshot s JOIN dependency_version v
                ON v.kind='reflection' AND v.object_id=s.task_id AND v.active=1
                WHERE s.task_id=? AND s.purpose='reflection'""", (task_id,)).fetchone()
            if reflection:
                saved = json.loads(reflection[0])
                item.update(title=saved['topic'], reflection=saved['content'])
    if item.get('review_id') and item['status'] == 'done':
        item['memory_updated'] = item['review_id'] in changed_reviews
    return True


def activity_page(app: 'ApplicationService', *, tab: str = 'pending', category: str = 'all',
                  offset: int = 0, limit: int = 12) -> dict[str, Any]:
    if (tab not in ('pending', 'recent', 'topics', 'pursuits') or category not in ('all', 'chat', 'reflection', 'review', 'work')
            or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50):
        raise ValueError('Invalid proactive activity page')
    if tab == 'pursuits':
        from .pursuits import page
        result = page(app, desktop=True, offset=offset, limit=limit)
        if not app.config.proactive.enabled:
            result['conditions'] = {'reflection':'disabled'}
        return result
    if tab == 'topics':
        with app.store.read_connection() as db:
            app.store.check_privacy(db)
            topics = db.execute("""SELECT i.id,i.title,i.origin,i.motivation,i.understanding,i.progress,i.question,
                i.next_action,i.updated_at,i.status,a.due_at,'topic' AS category
                FROM interest_topic i LEFT JOIN attention a ON a.id=i.attention_id AND a.status='pending'
                ORDER BY CASE i.status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END,
                i.updated_at DESC,i.id LIMIT ? OFFSET ?""", (limit + 1, offset)).fetchall()
            return dict(items=[dict(row) for row in topics[:limit]], has_more=len(topics)>limit, conditions={})
    now = app.proactive.clock()
    policy = app.notification_policy.snapshot()
    attention, standalone, methods, pending_review, epoch = _base_rows(app, tab, category)
    conditions = _conditions(app, now, policy, methods)
    if category == 'work':
        conditions = {'work': 'ready' if app.config.llm.ready else 'model_unavailable'}
    elif category == 'all' and any(row['method']=='work' and row['status'] in _ACTIVE for row in attention):
        conditions['work'] = 'ready' if app.config.llm.ready else 'model_unavailable'
    jobs = {job['id']: job for job in app.learning.store.proactive_review_summaries(
        [row['id'] for row in attention if row['method'] == 'maintenance'], _RECENT_LIMIT)}
    items = [_attention_item(row, jobs.get('review:attention-review:' + row['id']), now.isoformat()) for row in attention]
    for row in standalone:
        is_reflection = row['reflection']
        items.append({'id': 'task:' + row['task_id'], 'task_id': row['task_id'],
                      'category': 'reflection' if is_reflection else 'chat', 'status': _TASK_STATUS[row['task_status']],
                      'title': '自主思考' if is_reflection else row['title'],
                      'created_at': row['created_at'], 'updated_at': row['updated_at']})
    for job in jobs.values():
        if job['id'].startswith('review:proactive-review:'):
            items.append({'id': job['id'], 'review_id': job['id'], 'category': 'review', 'title': '复查待确认的记忆',
                          'task_id': job['task_id'], 'status': 'done' if job['status'] == 'completed' else job['status'],
                          'created_at': job['created_at'], 'updated_at': job['updated_at']})
    if tab == 'pending' and pending_review and 'review:' + pending_review not in jobs:
        items.append({'id': 'review:' + pending_review, 'category': 'review', 'status': 'pending', 'title': '复查待确认的记忆'})
    if tab == 'pending' and conditions.get('reflection') == 'ready' and app.proactive.reflection_settings()['free_enabled'] and not any(
            item['category'] == 'reflection' and item['status'] in _ACTIVE for item in items):
        items.append({'id': 'reflection:opportunity', 'category': 'reflection', 'status': 'pending', 'title': '自主思考'})
    items = [item for item in items if (category == 'all' or item['category'] == category)
             and (item['status'] in _ACTIVE) == (tab == 'pending')]
    if tab == 'pending':
        items.sort(key=lambda item: (item['status'] != 'running', item['status'] != 'paused',
                                     item.get('due_at') or '\U0010ffff', item['id']))
    else:
        items.sort(key=lambda item: (item.get('updated_at') or item['created_at'], item['id']), reverse=True)
        items = items[:_RECENT_LIMIT]
    page = items[offset:offset + limit]
    changed = app.learning.store.reviews_with_memory_changes(
        [item['review_id'] for item in page if item.get('review_id') and item['status'] == 'done'])
    with app.store.read_connection() as db:
        app.store.check_privacy(db)
        if epoch != db.execute('SELECT epoch FROM privacy_control WHERE id=1').fetchone()[0]:
            return {'items': [], 'has_more': False, 'conditions': conditions}
        visible = [item for item in page if _enrich(db, item, changed)]
    return {'items': visible, 'has_more': offset + limit < len(items), 'conditions': conditions}
