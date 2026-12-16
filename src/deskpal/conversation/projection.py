"""Task state publication into an already bound conversation timeline."""

import json
import sqlite3
from typing import Any

from deskpal.workflow.models import WorkflowBlocked
from deskpal.workflow.store import WorkflowStore, canonical


def quiet_reflection_failure(conn: sqlite3.Connection, task_id: str) -> bool:
    """只有尚未执行操作、尚未与用户交互的自主思考才允许静默失败。"""
    return conn.execute("""SELECT 1 FROM task_origin o JOIN task t ON t.id=o.task_id
        WHERE o.task_id=? AND o.kind='proactive'
          AND (EXISTS(SELECT 1 FROM audit_outbox e WHERE e.task_id=o.task_id AND e.event='character_reflection_submitted')
               OR (json_valid(o.basis) AND json_extract(o.basis,'$.purpose')='reflection'))
          AND coalesce(json_array_length(t.result,'$.tool_results'),0)=0
          AND NOT EXISTS(SELECT 1 FROM attempt a WHERE a.task_id=o.task_id)
          AND NOT EXISTS(SELECT 1 FROM conversation_exchange x WHERE x.task_id=o.task_id)
          AND NOT EXISTS(SELECT 1 FROM task_amendment m WHERE m.task_id=o.task_id)
          AND NOT EXISTS(SELECT 1 FROM audit_outbox e WHERE e.task_id=o.task_id
                         AND e.event='plan_confirmation_received')""", (task_id,)).fetchone() is not None


def publish_task_state(store: WorkflowStore, conn: sqlite3.Connection, task_id: str,
                       status: str, payload: Any, error: str | None) -> None:
    """Runs in the task transition transaction; never synthesizes old history."""
    link = conn.execute("SELECT * FROM turn_ref WHERE task_id=?", (task_id,)).fetchone()
    if link is None or not conn.execute("SELECT 1 FROM conversation_turn WHERE task_id=?", (task_id,)).fetchone():
        return
    try:
        store.check_privacy(conn, task_id)
    except WorkflowBlocked:
        return
    task = conn.execute("SELECT use_policy,scrubbed FROM task WHERE id=?", (task_id,)).fetchone()
    assert task is not None
    if task["scrubbed"]:
        return
    conn.execute("UPDATE conversation_item SET revision=revision+1 WHERE task_id=? AND kind='task_card' AND redacted_at IS NULL", (task_id,))
    conn.execute("UPDATE conversation SET timeline_revision=timeline_revision+1 WHERE id=?", (link["conversation_id"],))
    data = payload if isinstance(payload, dict) else {}
    text = data.get("response", data.get("reply", ""))
    if not isinstance(text, str):
        text = ""
    if status == "Cancelled":
        completed = conn.execute("SELECT 1 FROM attempt WHERE task_id=? AND status='Succeeded' LIMIT 1", (task_id,)).fetchone()
        text = ("后续步骤已取消；此前已完成的操作仍然保留，可查看执行记录。" if completed
                else "请求已取消，没有已完成的工具操作。")
    system_failure = status == "Failed"
    quiet_failure = status == "Failed" and quiet_reflection_failure(conn, task_id)
    if quiet_failure:
        # 与正常安静结束一致，仅撤下本轮预留的空消息与卡片，保留任务及诊断。
        conn.execute("""DELETE FROM conversation_item WHERE task_id=? AND body=''
                        AND kind IN ('assistant_message','task_card')""", (task_id,))
        conn.execute("UPDATE conversation_turn SET published=0,refs='[]',facts='[]' WHERE task_id=?", (task_id,))
        return
    if system_failure:
        # 失败说明由时间线按系统提示生成，避免后续学习把错误提示当作角色发言。
        text = ""
    elif not text:
        text = {"Waiting": "这项安排需要你确认后继续。", "NeedsReview": "这项工作需要重新审阅。",
                "Uncertain": "执行结果需要人工核实。",
                "Cancelled": "已取消这次请求。"}.get(status, "")
    if not text and "memory_id" in data and status == "Completed":
        text = "已保存这条记忆。"
    if not text and not system_failure:
        return
    if status == 'AwaitingInput':
        from .exchanges import question
        question(conn, task_id, text)
        conn.execute("UPDATE conversation_item SET body='',revision=revision+1 WHERE id=?", (task_id + ':assistant_message',))
    else:
        conn.execute("UPDATE conversation_item SET body=?,revision=revision+1 WHERE task_id=? AND kind='assistant_message' AND redacted_at IS NULL", (text, task_id))
    refs: dict[tuple[str, str], dict[str, Any]] = {}
    for row in conn.execute("SELECT kind,object_id,revision FROM dependency WHERE task_id=? UNION SELECT kind,object_id,revision FROM context_dependency WHERE task_id=?", (task_id, task_id)):
        version = conn.execute("SELECT use_policy FROM dependency_version WHERE kind=? AND object_id=? AND revision=? AND active=1", (row["kind"], row["object_id"], row["revision"])).fetchone()
        # Memory policy remains resolved externally at context admission. Keep
        # a restrictive policy here unless the entire task is cloud eligible.
        policy = str(version[0]) if version is not None else task["use_policy"]
        refs[(row["kind"], row["object_id"])] = {"kind": row["kind"], "id": row["object_id"], "revision": row["revision"], "use_policy": policy}
    origin = conn.execute("SELECT kind FROM task_origin WHERE task_id=?", (task_id,)).fetchone()
    for role in (("assistant",) if origin and origin[0] == "proactive" else ("user", "assistant")):
        source_id = task_id + ":" + role
        store.set_dependency_version("dialogue_turn", source_id, link["sequence"], use_policy=task["use_policy"])
        refs[("dialogue_turn", source_id)] = {"kind": "dialogue_turn", "id": source_id, "revision": link["sequence"], "use_policy": task["use_policy"]}
    frozen = list(refs.values())
    for item in conn.execute("SELECT id FROM conversation_item WHERE task_id=? AND redacted_at IS NULL", (task_id,)).fetchall():
        for ref in frozen:
            conn.execute("INSERT OR REPLACE INTO conversation_item_source VALUES(?,?,?,?,?)", (item[0], ref["kind"], ref["id"], ref["revision"], ref["use_policy"]))
    facts = []
    # Only the persisted execution ledger attests to a tool outcome.
    for attempt in conn.execute("SELECT result FROM attempt WHERE task_id=? AND status IN ('Succeeded','Failed') AND result IS NOT NULL ORDER BY step_index", (task_id,)):
        facts.append(canonical(json.loads(attempt[0])))
    # A mutable Waiting reply is displayable, but cannot become another turn's
    # evidence while its assistant source is still being replaced by a result.
    published = int(status in {"Completed", "Failed", "Cancelled"})
    conn.execute("UPDATE conversation_turn SET refs=?,facts=?,published=? WHERE task_id=?", (canonical(frozen), canonical(facts), published, task_id))
