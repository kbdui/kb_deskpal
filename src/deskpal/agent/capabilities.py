"""任务来源决定规划器能看到哪些工具，执行时还需重新授权。"""
from typing import Any

# 只有显式登记的无副作用工具才允许自动重试。未分类的新工具默认不重放。
READ_ONLY_TOOLS = frozenset({"time", "echo", "read_text", "run_python", "analyze_table", "document_search", "document_classify",
    "read_document", "search_documents",
    "calendar_list", "calendar_events", "timer_list", "timer_events", "memory_search", "role_read", "task_list",
    "notification_status", "attention_list", "tool_result_page", "topic_list", "work_history", "character_goal_list"})
WORKSPACE_EDITS = frozenset({"write_text", "python_to_file", "plot_chart", "create_document",
                             "document_copy", "document_move", "document_delete"})
DESKTOP_USER = "用户从桌面提交"

PROACTIVE_MANAGEMENT = frozenset({'attention_schedule', 'attention_update', 'attention_end',
    'reflection_record', 'work_checkpoint', 'topic_save',
    'character_goal_create', 'character_goal_update', 'character_goal_status'})
BACKGROUND_TOOLS = READ_ONLY_TOOLS | PROACTIVE_MANAGEMENT


def planning_tools(core: Any, task_id: str) -> tuple[Any, ...]:
    context = core._channels.context(task_id) if core._channels else None
    tools = tuple(spec for spec in core.tools.list_tools()
                  if spec.name not in {'memory_remember', 'memory_correct', 'memory_forget'})
    if context:
        runtime = core._channels.runtime(context)
        from deskpal.tools.models import ToolCall
        return tuple(spec for spec in tools if runtime.allowed(context, ToolCall(spec.name)))
    channel_only = core._channels.channel_tools() if core._channels else frozenset()
    tools = tuple(spec for spec in tools if spec.name not in channel_only)
    if core._journal and core._journal.origin(task_id)['kind'] == 'proactive':
        if core._channels:
            from deskpal.proactive.pursuits import current
            app = core._channels.app
            with app.store.read_connection() as db:
                if current(db, task_id):
                    allowed = BACKGROUND_TOOLS - {'attention_schedule','attention_update','attention_end'}
                    if app.workspace_edit_settings()['auto_edit_enabled']:
                        allowed |= WORKSPACE_EDITS
                    return tuple(spec for spec in tools if spec.name in allowed)
        return tuple(spec for spec in tools if spec.name != 'role_update' and
                     (spec.name in BACKGROUND_TOOLS or int(spec.permission_level) > 0))
    return tuple(spec for spec in tools if spec.name not in {'reflection_record', 'work_history'})
