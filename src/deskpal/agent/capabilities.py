"""任务来源决定规划器能看到哪些工具，执行时还需重新授权。"""
from deskpal.tools.models import ToolSpec

# 只有显式登记的无副作用工具才允许自动重试。未分类的新工具默认不重放。
READ_ONLY_TOOLS = frozenset({"time", "echo", "read_text", "run_python", "analyze_table", "document_search", "document_classify",
    "read_document", "search_documents",
    "calendar_list", "calendar_events", "timer_list", "timer_events", "memory_search", "role_read", "task_list",
    "notification_status", "attention_list", "tool_result_page", "topic_list", "work_history", "character_goal_list"})
WORKSPACE_EDITS = frozenset({"write_text", "python_to_file", "plot_chart", "create_document",
                             "document_copy", "document_move", "document_delete"})

PROACTIVE_MANAGEMENT = frozenset({'attention_schedule', 'attention_update', 'attention_end',
    'reflection_record', 'work_checkpoint', 'topic_save',
    'character_goal_create', 'character_goal_update', 'character_goal_status'})
BACKGROUND_TOOLS = READ_ONLY_TOOLS | PROACTIVE_MANAGEMENT


RETIRED_WRITES = frozenset({'memory_remember', 'memory_correct', 'memory_forget'})
GOAL_TOOLS = BACKGROUND_TOOLS - {'attention_schedule', 'attention_update', 'attention_end'}


def native_visible(spec: ToolSpec, *, proactive: bool) -> bool:
    if spec.name in RETIRED_WRITES:
        return False
    if proactive:
        return spec.name != 'role_update' and (spec.name in BACKGROUND_TOOLS or int(spec.permission_level) > 0)
    return spec.name not in {'reflection_record', 'work_history'}
