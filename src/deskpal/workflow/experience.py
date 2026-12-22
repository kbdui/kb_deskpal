"""在任务提交事务内索引工作事件。只引用执行账本，不保存请求、工具参数或文件正文。"""

from hashlib import sha256
import json
from pathlib import PureWindowsPath
import sqlite3
from typing import Any

from .store import canonical


_GOAL_CHANGES = frozenset({'character_goal_create', 'character_goal_update', 'character_goal_status'})


def register(db: sqlite3.Connection, task_id: str, result: dict[str, Any]) -> None:
    from deskpal.agent.capabilities import WORKSPACE_EDITS

    if not result.get('tool_results') or db.execute(
        "SELECT 1 FROM context_snapshot WHERE task_id=? AND purpose='plugin_execution'", (task_id,)
    ).fetchone():
        return
    tools = (*sorted(WORKSPACE_EDITS | _GOAL_CHANGES), 'work_checkpoint', 'topic_save')
    rows = db.execute(f"""SELECT id, json_extract(result,'$.tool_name') AS tool,
        json_extract(result,'$.output.id') AS object_id FROM attempt
        WHERE task_id=? AND status='Succeeded' AND json_extract(result,'$.success')=1
        AND json_extract(result,'$.outcome')='known'
        AND json_extract(result,'$.tool_name') IN ({','.join('?' for _ in tools)})
        ORDER BY step_index""", (task_id, *tools)).fetchall()
    if not rows:
        return
    run = db.execute("""SELECT g.goal_id,w.root_task,w.number,i.topic_id FROM attention_run a
        LEFT JOIN character_goal_step g USING(attention_id)
        LEFT JOIN work_stage w USING(attention_id)
        LEFT JOIN work_item i USING(root_task) WHERE a.task_id=?""", (task_id,)).fetchone()
    goals = {row['object_id'] for row in rows if row['tool'] in _GOAL_CHANGES and isinstance(row['object_id'], str)}
    topics = {row['object_id'] for row in rows if row['tool'] == 'topic_save' and isinstance(row['object_id'], str)}
    if run and run['goal_id']:
        goals.add(run['goal_id'])
    if run and run['topic_id']:
        topics.add(run['topic_id'])
    receipt = result.get('learning_receipt')
    organized = isinstance(receipt, dict) and receipt.get('status') in (
        'completed', 'delivery_partial', 'delivery_pending')
    # 当轮整理会省略目标管理工具的原始输出。若没有对应的自主目标上下文，保留可供评估的回执。
    if goals and not (run and run['goal_id']):
        organized = False
    event = dict(attempts=[row['id'] for row in rows], goals=sorted(goals), topics=sorted(topics),
                 root=run['root_task'] if run and run['root_task'] else task_id,
                 stage=run['number'] if run else None, pending=not organized)
    body = canonical(event)
    db.execute("INSERT INTO context_snapshot VALUES(?,'work_event',?,?)",
               (task_id, sha256(body.encode()).hexdigest(), body))
    db.execute("""INSERT INTO dependency_version(kind,object_id,revision,active,use_policy)
        SELECT 'work_event',id,1,1,use_policy FROM task WHERE id=?""", (task_id,))


def read(db: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """恢复当时已确认的操作，目标名称只作背景，当前文件是否存在须另行核实。"""
    row = db.execute("""SELECT s.items,s.digest,t.use_policy,t.updated_at,r.conversation_id
        FROM context_snapshot s JOIN task t ON t.id=s.task_id
        JOIN dependency_version v ON v.kind='work_event' AND v.object_id=t.id
            AND v.active=1 AND v.revision=1 AND v.use_policy=t.use_policy
        LEFT JOIN turn_ref r ON r.task_id=t.id LEFT JOIN conversation c ON c.id=r.conversation_id
        WHERE s.task_id=? AND s.purpose='work_event' AND t.status='Completed' AND t.scrubbed=0
        AND (c.id IS NULL OR (c.deleted_at IS NULL AND c.context_epoch=r.epoch))""", (task_id,)).fetchone()
    if not row or sha256(row['items'].encode()).hexdigest() != row['digest']:
        return None
    event = json.loads(row['items'])
    actions = []
    for attempt in db.execute("""SELECT json_extract(result,'$.tool_name') AS tool,
        json_extract(result,'$.output.path') AS path FROM attempt WHERE task_id=?
        AND id IN (SELECT value FROM json_each(?)) AND status='Succeeded'
        AND json_extract(result,'$.success')=1 AND json_extract(result,'$.outcome')='known'
        ORDER BY step_index""", (task_id, canonical(event['attempts']))):
        text = attempt['tool']
        path = attempt['path']
        if isinstance(path, str) and path and len(path.encode()) <= 512:
            file = PureWindowsPath(path)
            if not file.anchor and '..' not in file.parts and not any(ord(ch) < 32 for ch in path):
                text += ' ' + file.as_posix()
        actions.append(text)
    if not actions or len(actions) != len(event['attempts']):
        return None
    labels = []
    for table, key in (('character_goal', 'goals'), ('interest_topic', 'topics')):
        if event[key]:
            labels.extend(r[0] for r in db.execute(f"""SELECT title FROM {table}
                WHERE id IN (SELECT value FROM json_each(?)) AND use_policy='cloud_allowed'
                ORDER BY id LIMIT 2""", (canonical(event[key]),)) if len(r[0].encode()) <= 256)
    stage = f"第{event['stage']}次续做，" if event.get('stage') else ''
    summary = stage + '已成功执行 ' + '、'.join(actions[:8])
    if len(actions) > 8:
        summary += f' 等共 {len(actions)} 步'
    return dict(content=summary, origin='tool_result', role='tool', published=False,
                created_at=row['updated_at'], use_policy=row['use_policy'], source_task_id=task_id,
                source_session_id=row['conversation_id'] or 'single:' + task_id,
                experience_metadata=dict(kind='work_event', related=labels, root=event['root'],
                                         goals=event['goals'], topics=event['topics']))
