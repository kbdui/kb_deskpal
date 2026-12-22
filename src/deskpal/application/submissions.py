"""把不同入口的请求绑定到可恢复的任务；登记与入队共用 Dispatcher 的事务。"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Any
from uuid import uuid4

from deskpal.agent.core import AgentCore
from deskpal.config import AppConfig
from deskpal.conversation.repository import ConversationRepository
from deskpal.tasks.models import Task
from deskpal.workflow.execution import DESKTOP_USER, ChannelContext, read_channel
from deskpal.workflow.store import canonical
from deskpal.workflow.humanization import HumanizationStore
from deskpal.workflow.journal import ExecutionJournal
from deskpal.workflow.models import WorkflowBlocked

from .dispatcher import SubmissionDispatcher


@dataclass(frozen=True)
class SubmissionService:
    config: AppConfig
    dispatcher: SubmissionDispatcher
    journal: ExecutionJournal
    turns: HumanizationStore
    conversations: ConversationRepository

    def submit(self, request: str, *, command_id: str | None = None,
               authorized_tools: Iterable[str] = (), high_risk_authorized_tools: Iterable[str] = (),
               dependencies: tuple[Any, ...] = (), use_policy: str | None = None,
               conversation_id: str | None = None,
               expected_conversation_epoch: int | None = None,
               expected_context_epoch: int | None = None, desktop_user: bool = False, uploads: tuple = ()) -> Task:
        if not self.config.llm.ready:
            raise WorkflowBlocked("模型连接尚未配置，请在设置 → 模型连接中填写 DeepSeek API 密钥。")
        resolved_policy = ("cloud_allowed" if self.config.llm.request_use_default else "local_only") if use_policy is None else use_policy
        if expected_context_epoch is not None:
            if expected_conversation_epoch is not None and expected_conversation_epoch != expected_context_epoch:
                raise ValueError("Conflicting conversation context epochs")
            expected_conversation_epoch = expected_context_epoch
        if (conversation_id is None) != (expected_conversation_epoch is None):
            raise ValueError("Conversation identity and expected epoch must be supplied together")

        if uploads and (conversation_id is None or resolved_policy != "cloud_allowed" or not self.config.llm.supported):
            from deskpal.conversation.uploads import UploadError
            raise UploadError("附件需要可用的 DeepSeek 连接并允许云端处理。")
        submission_command = str(uuid4()) if command_id is None else command_id

        def register(task: Task) -> None:
            with self.journal.store.read_connection() as connection:
                receipt = connection.execute("SELECT operation,result_identity FROM conversation_receipt WHERE command_id=?", (submission_command,)).fetchone()
                if receipt is not None and (receipt["operation"] != "submit" or receipt["result_identity"] != task.id):
                    raise ValueError("Command ID already belongs to another application operation")
            if conversation_id is not None:
                assert expected_conversation_epoch is not None
                if desktop_user and self.turns.turn(task.id) is None:
                    self.journal.set_origin(task.id, "user", DESKTOP_USER, desktop=True)
                self.conversations.bind(task.id, conversation_id,
                    expected_conversation_epoch, command_id=submission_command)
                from deskpal.conversation.uploads import bind
                with self.journal.store.transaction() as db:
                    bind(db, task.id, task.id + ":user_message", uploads, replay=receipt is not None)
                return
            prior = self.turns.turn(task.id)
            identity = "single:" + task.id
            epoch = 0
            if prior is not None:
                if prior["conversation_id"] != identity or prior["epoch"] != epoch:
                    raise ValueError("Command retry cannot change its conversation")
                return
            sequence = 1
            self.turns.bind_turn(task.id, identity, epoch, sequence)
            for role in ("user", "assistant"):
                self.journal.store.set_dependency_version("dialogue_turn", task.id + ":" + role,
                    sequence, use_policy=resolved_policy)

        return self.dispatcher.submit(request, command_id=submission_command,
            authorized_tools=AgentCore._authorization(authorized_tools),
            high_risk_authorized_tools=AgentCore._authorization(high_risk_authorized_tools),
            dependencies=dependencies, use_policy=resolved_policy, register=register)

    def submit_proactive(self, goal: str, basis: str, command_id: str, *, use_policy: str = "cloud_allowed",
                         conversation: tuple[str, int] | None = None) -> Task:
        """P5 协调器的统一入口：仍由 Dispatcher / Core 工作，不伪造用户消息。"""
        if not goal.strip() or len(goal.encode("utf-8")) > 8192:
            raise ValueError("Invalid proactive goal")
        return self.dispatcher.submit(goal, origin="proactive", command_id=command_id, authorized_tools=frozenset(),
            high_risk_authorized_tools=frozenset(), use_policy=use_policy,
            register=lambda task: self._register_proactive(task, basis, command_id, conversation))

    def _register_proactive(self, task: Task, basis: str, command_id: str,
                            conversation: tuple[str, int] | None) -> None:
        self.journal.set_origin(task.id, "proactive", basis)
        if conversation is None:
            default = self.conversations.ensure_default()
            conversation = (default['id'], default['context_epoch'])
        self.conversations.bind(task.id, *conversation, command_id=command_id, proactive=True)

    def submit_channel(self, context: ChannelContext, request: str, command_id: str) -> Task:
        """渠道已在宿主核验。快照与新任务原子登记，重放必须是同一账号和会话。"""
        def register(task: Task) -> None:
            with self.journal.store.transaction() as db:
                previous = read_channel(db, task.id)
                if previous is not None:
                    if previous != context:
                        raise WorkflowBlocked('渠道任务编号已用于其他上下文')
                    return
                body = canonical(asdict(context))
                db.execute("INSERT INTO context_snapshot VALUES(?,?,?,?)",
                           (task.id, 'plugin_execution', sha256(body.encode()).hexdigest(), body))

        return self.dispatcher.submit(
            request, command_id=command_id, origin='plugin', authorized_tools=frozenset(),
            high_risk_authorized_tools=frozenset(), register=register,
        )
