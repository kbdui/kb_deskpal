"""模型可见的关注清单和变更。执行时重新核对来源、状态和读取时的版本。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from typing import Any, TYPE_CHECKING

from deskpal.workflow.store import canonical

if TYPE_CHECKING:
    from .coordinator import ProactiveCoordinator


class AttentionConflict(ValueError):
    """可安全交给规划模型的操作失败原因。"""


def version(row: dict[str, Any]) -> str:
    # 同一周期记录会反复回到 pending，单看状态无法识别已经过期的操作。
    return sha256(canonical(row).encode()).hexdigest()[:16]


def _view(row: dict[str, Any]) -> dict[str, Any]:
    return dict(id=row['id'], revision=version(row), goal=row['goal'], reason=row['basis'],
                method=row['method'], status=row['status'], due_at=row['due_at'], repeat_hours=row['repeat_hours'])


def active(coordinator: 'ProactiveCoordinator', offset: int = 0, query: str = '') -> dict[str, Any]:
    if type(offset) is not int or not 0 <= offset <= coordinator.MAX_ATTENTIONS:
        raise AttentionConflict('分页位置无效。')
    items: list[dict[str, Any]] = []
    size = 0
    while True:
        with coordinator.store.read_connection() as db:
            coordinator.store.check_privacy(db)
            rows = db.execute("""SELECT * FROM attention WHERE status IN ('pending','running','blocked') AND goal<>''
                AND source_key NOT LIKE 'pursuit:%'
                AND (instr(lower(goal),lower(?)) OR instr(lower(basis),lower(?)))
                ORDER BY due_at,id LIMIT 16 OFFSET ?""", (query.strip(), query.strip(), offset)).fetchall()
        for raw in rows:
            row = dict(raw)
            if coordinator.valid(row):
                item = _view(row)
                length = len(canonical(item).encode())
                if items and (len(items) >= 10 or size + length > 10000):
                    return dict(items=items, next_offset=offset)
                items.append(item)
                size += length
            offset += 1
        if len(rows) < 16:
            return dict(items=items, next_offset=None)


def for_learning(coordinator: 'ProactiveCoordinator', task_id: str, conversation_id: str,
                 refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只捎带本轮依据或本会话相关的待处理事项，不把周期委托交给自动整理。"""
    keys = [[ref['kind'], ref['id']] for ref in refs if ref.get('available', True)]
    with coordinator.store.read_connection() as db:
        coordinator.store.check_privacy(db)
        rows = db.execute("""WITH evidence AS (
            SELECT json_extract(value,'$[0]') kind, json_extract(value,'$[1]') object_id FROM json_each(?)
        ), matches AS (
            SELECT a.id, max(e.object_id IS NOT NULL) AS direct
            FROM attention a JOIN json_each(a.refs) r
            LEFT JOIN evidence e ON e.kind=json_extract(r.value,'$.kind') AND e.object_id=json_extract(r.value,'$.id')
            LEFT JOIN turn_ref t ON json_extract(r.value,'$.kind')='dialogue_turn'
                AND t.task_id=substr(json_extract(r.value,'$.id'),1,instr(json_extract(r.value,'$.id'),':')-1)
            WHERE a.status='pending' AND a.repeat_hours IS NULL AND a.goal<>''
                AND NOT EXISTS(SELECT 1 FROM work_checkpoint w WHERE w.attention_id=a.id)
                AND (e.object_id IS NOT NULL OR t.conversation_id=?)
            GROUP BY a.id
        ) SELECT a.* FROM matches m JOIN attention a ON a.id=m.id
          ORDER BY m.direct DESC,a.due_at,a.id LIMIT 16""", (canonical(keys), conversation_id)).fetchall()
    items: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if any(ref['id'] in {task_id, task_id + ':user', task_id + ':assistant'} for ref in json.loads(row['refs'])):
            continue
        # 避免截去否定词；长事项仍可在规划时按页完整读取。
        if len(row['goal'].encode()) + len(row['basis'].encode()) <= 800 and coordinator.valid(row):
            items.append(_view(row))
            if len(items) == 4:
                break
    return items


def _updated(row: dict[str, Any], fields: dict[str, Any], now: datetime) -> dict[str, Any]:
    if row['status'] != 'pending' or not fields:
        raise AttentionConflict('仅可调整待处理事项，请提供要修改的字段。')
    result = dict(row)
    for key, column in (('goal', 'goal'), ('reason', 'basis')):
        if key in fields:
            value = fields[key].strip()
            if not value or len(value.encode()) > 4096:
                raise AttentionConflict('关注内容和理由不能为空，且各自不得超过 4096 字节。')
            result[column] = value
    if 'repeat_hours' in fields:
        hours = fields['repeat_hours']
        if row['method'] != 'review' or type(hours) is not int or not 1 <= hours <= 720:
            raise AttentionConflict('仅主动跟进可设周期，间隔为 1 至 720 个整小时。')
        result['repeat_hours'] = hours
    if 'due_at' in fields:
        try:
            due = datetime.fromisoformat(fields['due_at'])
            if due.tzinfo is None:
                raise ValueError
            due = due.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            raise AttentionConflict('请提供带时区的日期和时间。') from None
        horizon = now + timedelta(days=31 if result['repeat_hours'] else 7)
        if not now < due < horizon:
            raise AttentionConflict('下次时间必须晚于现在，一次性关注在 7 天内，周期跟进在 31 天内。')
        result['due_at'] = due.isoformat()
        result['expires_at'] = min(due + timedelta(days=1), horizon).isoformat()
    return result


def change(coordinator: 'ProactiveCoordinator', task_id: str, *, user: bool, end: bool,
           id: str = '', revision: str = '', user_quote: str = '', receipt: str = '', memory_changes: dict[str, Any] | None = None,
           **fields: Any) -> dict[str, Any]:
    """无编号仅能结束本轮自身。后台整理与主动工具都不能改动用户周期委托。"""
    with coordinator.store.read_connection() as db:
        coordinator.store.check_privacy(db)
        if receipt and db.execute('SELECT 1 FROM proactive_meta WHERE key=?', ('change:' + receipt,)).fetchone():
            return dict(id=id, status='previously_applied')
        if id:
            raw = db.execute('SELECT * FROM attention WHERE id=?', (id,)).fetchone()
        elif end and not user and not revision:
            raw = db.execute("SELECT * FROM attention WHERE task_id=? AND status='running'", (task_id,)).fetchone()
        else:
            raise AttentionConflict('请先用 attention_list 查找目标，再提供 id 和 revision。')
    if not raw or raw['status'] not in {'pending', 'running', 'blocked'}:
        raise AttentionConflict('未找到仍在关注的对应事项，没有执行修改。')
    row = dict(raw)
    if row['source_key'].startswith('pursuit:'):
        raise AttentionConflict('请通过自主目标管理该事项。')
    with coordinator.store.read_connection() as db:
        if db.execute('SELECT 1 FROM work_checkpoint WHERE attention_id=?', (row['id'],)).fetchone():
            if not end or not user:
                raise AttentionConflict('阶段续办只能由用户停止，不能改写交接内容。')
    if id and revision != version(row):
        raise AttentionConflict('关注已变化或版本缺失，请重新查询后判断。')
    if 'repeat_hours' in fields:
        with coordinator.store.read_connection() as db:
            if db.execute('SELECT 1 FROM work_checkpoint WHERE attention_id=? UNION ALL SELECT 1 FROM interest_topic WHERE attention_id=?', (row['id'], row['id'])).fetchone():
                raise AttentionConflict('阶段续办不能改为周期任务。')
    if row['repeat_hours'] is not None or 'repeat_hours' in fields:
        if not user:
            raise AttentionConflict('周期跟进由用户明确委托，后台不能调整或结束。')
        # 模型判断语义，宿主只接受来自本次请求或用户实际补充的原话。
        with coordinator.store.read_connection() as db:
            words = db.execute("""SELECT request FROM task WHERE id=? AND scrubbed=0
                UNION ALL SELECT body FROM conversation_exchange WHERE task_id=? AND kind='user_message' AND redacted_at IS NULL
                UNION ALL SELECT content FROM task_amendment WHERE task_id=?""", (task_id, task_id, task_id))
            if not user_quote.strip() or not any(user_quote in entry[0] for entry in words):
                raise AttentionConflict('请提供本轮明确调整或停止周期跟进的用户原话 user_quote；用户未要求时保留。')
    if row['status'] == 'running' and not (end and (row['task_id'] == task_id or user and row['repeat_hours'])):
        raise AttentionConflict('该事项正在执行，无法这样修改。停止运行中的任务请使用任务控制。')
    # 同批复查可能刚修订了关注依据。仅采纳本批已提交的替换关系，不能追认其它并发修改。
    checked = row
    if memory_changes:
        refs = json.loads(row['refs'])
        for ref in refs:
            if ref['kind'] == 'memory' and ref['id'] in memory_changes:
                ref['id'], ref['revision'] = memory_changes[ref['id']]
        checked = {**row, 'refs': canonical(refs)}
    if not coordinator.valid(checked):
        raise AttentionConflict('关注已过期、停用或来源已变化，未执行修改。')
    updated = {**row, 'status': 'ended'} if end else _updated(checked, fields, coordinator.clock())
    with coordinator.store.transaction() as db:
        coordinator.store.check_privacy(db)
        current = db.execute('SELECT * FROM attention WHERE id=?', (row['id'],)).fetchone()
        if not current or dict(current) != row:
            raise AttentionConflict('关注已变化，请重新查询后判断。')
        db.execute("""UPDATE attention SET goal=:goal,basis=:basis,refs=:refs,due_at=:due_at,expires_at=:expires_at,
                      repeat_hours=:repeat_hours,status=:status WHERE id=:id""", updated)
        if receipt:
            db.execute("INSERT INTO proactive_meta VALUES(?,?)", ('change:' + receipt, row['id']))
        coordinator.store.record_event('attention_ended' if end else 'attention_updated', task_id,
                                       {'attention_id': row['id'], 'fields': sorted(fields)})
    if end:
        return dict(id=row['id'], status='ended', stopped_future_only=bool(row['repeat_hours']))
    return {**_view(updated), 'changed': updated != row}
