"""任务来源决定规划器能看到哪些工具，执行时还需重新授权。"""
from typing import Any

from .loop import READ_ONLY_TOOLS

PROACTIVE_MANAGEMENT = frozenset({'attention_schedule', 'attention_update', 'attention_end',
    'reflection_record', 'work_checkpoint', 'topic_save'})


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
        return tuple(spec for spec in tools if spec.name != 'role_update' and
                     (spec.name in READ_ONLY_TOOLS | PROACTIVE_MANAGEMENT or int(spec.permission_level) > 0))
    return tuple(spec for spec in tools if spec.name != 'reflection_record')
