"""执行结束后的学习、回执表达和投递选择。任务提交与隐私锁仍归 Core。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from deskpal.llm.ports import LLMProvider
from deskpal.planner.models import Plan
from deskpal.response.composer import ResponseComposer
from deskpal.response.templates import attach_web_sources, memory_receipt_fallback, tool_response_fallback
from deskpal.workflow.execution import ExecutionContext
from deskpal.workflow.models import TaskCancellationRequested, WorkflowBlocked

from .context import PreparedTurn
from .feedback import TurnFeedback


def collect_feedback(
    feedback: TurnFeedback | None, *, task_id: str, request: str, plan: Plan,
    observations: tuple[dict[str, Any], ...], prepared: PreparedTurn | None,
    boundary: Callable[[str], None], warnings: list[str],
) -> dict[str, Any]:
    """整理失败不重放已完成操作。取消和隐私变化必须交还主流程。"""
    if not (plan.organize_memory or plan.memory_requests):
        return {'status': 'skipped', 'reason': 'model_deferred', 'saved_understandings': []}
    if feedback is None or plan.action == 'clarify':
        return {'status': 'not_run', 'saved_understandings': []}
    try:
        warnings.extend(feedback.finish(task_id=task_id, request=request, response=plan.reply,
                                        observations=observations, context=prepared))
    except (TaskCancellationRequested, WorkflowBlocked):
        raise
    except Exception:
        warnings.append("本轮反馈整理失败；已完成操作保留，继续发布实际结果。")
    boundary(task_id)
    receipt = getattr(feedback, 'receipt', None)
    if not callable(receipt):
        return {'status': 'not_run', 'saved_understandings': []}
    try:
        return receipt(task_id)
    except (TaskCancellationRequested, WorkflowBlocked):
        raise
    except Exception:
        warnings.append("本轮学习回执暂不可用，不能确认保存成功。")
        return {'status': 'unavailable', 'saved_understandings': []}


@dataclass(frozen=True)
class TurnCompletion:
    execution: ExecutionContext
    plan: Plan
    facts: tuple[dict[str, Any], ...]
    receipt: dict[str, Any]

    @property
    def needs_expression(self) -> bool:
        return (not self.execution.tool_delivery and self.plan.action == 'answer'
                and bool(self.plan.memory_requests))

    def _receipt_facts(self) -> tuple[dict[str, Any], ...]:
        return tuple(item for item in self.facts if item['tool_name'] != 'memory_search')

    def fallback(self) -> str:
        if self.needs_expression:
            summary = memory_receipt_fallback(self.plan.memory_requests, self.receipt)
            facts = self._receipt_facts()
            if facts:
                summary += "\n" + tool_response_fallback(facts, expression_failed=False)
            return summary
        return tool_response_fallback(self.facts) if self.facts else "回复暂不可用，请重试。"

    def _safe_draft(self) -> str:
        if any(item['action'] == 'forget' for item in self.plan.memory_requests):
            reports = self.receipt.get('management') or ()
            if self.receipt.get('status') in {'delivery_pending', 'delivery_partial', 'unavailable'} or any(
                isinstance(item, dict) and item.get('action') == 'forget' and item.get('status') == 'applied'
                for item in reports
            ):
                return ''
        return self.plan.reply.strip()

    def express(
        self, client: LLMProvider, *, request: str, prepared: PreparedTurn | None, style: str,
        requirements: tuple[str, ...], rejected: bool, warnings: list[str],
    ) -> str:
        clock = next((item for item in prepared.planning_items if item.get('kind') == 'context_clock'),
                     None) if prepared else None
        composed = ResponseComposer(client).compose(
            request=request, draft=self._safe_draft(), style=style, additional_requirements=requirements,
            authorization_rejected=rejected, memory_management_requested=True, learning_receipt=self.receipt,
            tool_results=self._receipt_facts(), context_clock=clock,
            structured=getattr(client, 'supports_json_output', False) is True,
        )
        warnings.extend(f"response_diagnostic:{item.group}:{item.field}:{item.code}"
                        for item in composed.diagnostics[:8])
        if not composed.reply_text:
            raise ValueError(composed.degraded_reason or 'Empty expression response')
        if composed.degraded_reason:
            warnings.append(composed.degraded_reason)
        return composed.reply_text

    def deliver(self, response: str, can_publish: Callable[[str], bool] | None) -> str:
        """在提交锁内最后判断，避免降级文本覆盖安静决定或重复发送渠道消息。"""
        if self.execution.tool_delivery or self.plan.action == 'quiet':
            return ''
        if self.execution.origin == 'proactive' and can_publish and not can_publish(self.execution.task_id):
            return ''
        if response and self.plan.action == 'answer':
            return attach_web_sources(response, self.facts)
        return response
