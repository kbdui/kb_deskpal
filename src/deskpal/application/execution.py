"""统一规划可见性、执行前复核和工作区授权。权限不随计划持久化。"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from deskpal.agent.capabilities import GOAL_TOOLS, READ_ONLY_TOOLS, RETIRED_WRITES, WORKSPACE_EDITS, native_visible
from deskpal.plugins.execution import ChannelHost
from deskpal.proactive import pursuits
from deskpal.tools.models import ToolCall, ToolSpec
from deskpal.workflow.execution import ActionDenied, ExecutionContext
from deskpal.workflow.journal import ExecutionJournal
from deskpal.workflow.models import WorkflowBlocked


@dataclass(frozen=True)
class ExecutionPolicy:
    journal: ExecutionJournal
    channels: ChannelHost
    auto_edit: Callable[[], bool]
    proactive_enabled: Callable[[], bool]
    workspace_key: Callable[[], str]

    def resolve(self, task_id: str) -> ExecutionContext:
        return self.journal.execution(task_id)

    def read_only(self, context: ExecutionContext) -> frozenset[str]:
        if not context.channel:
            return READ_ONLY_TOOLS
        runtime = self.channels.runtime(context.channel)
        return READ_ONLY_TOOLS | frozenset(getattr(runtime, 'read_only_tools', ()))

    def planning_tools(self, context: ExecutionContext, tools: Iterable[ToolSpec]) -> tuple[ToolSpec, ...]:
        available = (spec for spec in tools if spec.name not in RETIRED_WRITES)
        if context.channel:
            runtime = self.channels.runtime(context.channel)
            return tuple(s for s in available if runtime.allowed(context.channel, ToolCall(s.name)))
        reserved = self.channels.channel_tools()
        native = (s for s in available if s.name not in reserved)
        if context.goal_id:
            allowed = GOAL_TOOLS | WORKSPACE_EDITS if self.auto_edit() else GOAL_TOOLS
            return tuple(s for s in native if s.name in allowed)
        free = context.free_reflection
        return tuple(s for s in native if native_visible(s, proactive=context.origin == 'proactive')
                     and not (free and s.name in WORKSPACE_EDITS))

    def check(self, task_id: str, call: ToolCall, spec: ToolSpec) -> bool | None:
        """True 仅表示渠道预授权。其他任务继续检查沙箱与本轮授权。"""
        context = self.resolve(task_id)
        if call.name in RETIRED_WRITES:
            raise ActionDenied('记忆修改由本轮记忆整理处理。')
        if self.channels.policy.check_context(context.channel, call):
            return True
        if context.goal_id:
            with self.journal.store.read_connection() as db:
                pursuits.check_action(db, context, call, auto_edit=self.auto_edit(),
                                      enabled=self.proactive_enabled(), active_workspace=self.workspace_key())
        elif context.free_reflection and call.name in WORKSPACE_EDITS:
            raise ActionDenied('自由思考时请先建立自主目标，到期后在该目标的创作目录行动。')
        elif context.origin == 'proactive' and not native_visible(spec, proactive=True):
            raise WorkflowBlocked('主动任务不能代替用户发起这项内部管理操作。')
        return None

    def workspace_preapproved(self, task_id: str, tool_name: str) -> bool:
        if tool_name not in WORKSPACE_EDITS or not self.auto_edit():
            return False
        context = self.resolve(task_id)
        if context.origin != 'proactive':
            return context.desktop
        if context.free_reflection:
            return False
        if context.root_task:
            return context.work_origin == 'character' or (
                context.work_origin == 'desktop' and context.root_is_desktop
            )
        return True
