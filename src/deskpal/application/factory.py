"""Composition root: concrete adapters and resource ownership live here."""

from contextlib import ExitStack
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import ApplicationService

from deskpal.agent.core import AgentCore
from deskpal.agent.ports import CompanionPort
from deskpal.companion import CompanionRuntime
from deskpal.config import AppConfig, ConfigError, load_config
from deskpal.database_versions import check_profile_versions
from deskpal.execution_log import ExecutionLog, JsonlExecutionLog
from deskpal.llm.ports import LLMProvider
from deskpal.llm.providers import OfflineLLMProvider, OpenAILLMProvider, UnavailableLLMProvider
from deskpal.memory.contracts import EmbeddingProvider, MemoryEvaluator
from deskpal.memory.repository import SQLiteMemoryRepository
from deskpal.memory.coordinator import MemoryCoordinator
from deskpal.memory.retrieval import MemoryRetriever
from deskpal.memory.embedding import FastEmbedProvider
from deskpal.memory.evaluation import LLMMemoryEvaluator
from deskpal.planner.llm_planner import LLMPlanner
from deskpal.planner.ports import Planner
from deskpal.plugins.manifest import FILES, SCHEDULE, SCREEN
from deskpal.scheduling import SchedulingService
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.tasks.manager import InMemoryTaskManager
from deskpal.tasks.ports import TaskManager
from deskpal.tools.manager import BuiltinToolManager
from deskpal.tools.ports import Tool
from deskpal.tools.calendar import calendar_tools
from deskpal.tools.timer import timer_tools
from deskpal.tools.documents import DocumentSearchTool, DocumentClassifyTool, DocumentCopyTool, DocumentMoveTool, DocumentDeleteTool
from deskpal.tools.screenshot import ScreenshotBackend, ScreenshotCaptureTool
from deskpal.workflow.ports import ExecutionJournalPort


def create_agent(config: AppConfig | None = None, *, planner: Planner | None = None,
                 screenshot_backend: ScreenshotBackend | None = None,
                 embedding: EmbeddingProvider | None = None,
                 memory_evaluator: MemoryEvaluator | None = None) -> AgentCore:
    """V0.3 low-level synchronous factory, with process-local task storage.

    Use create_application for the V0.4 production queue/recovery lifecycle.
    """
    return _create_core(config, planner=planner, screenshot_backend=screenshot_backend,
                        embedding=embedding, memory_evaluator=memory_evaluator)


def _create_core(config: AppConfig | None = None, *, planner: Planner | None = None,
                 screenshot_backend: ScreenshotBackend | None = None,
                 embedding: EmbeddingProvider | None = None,
                 memory_evaluator: MemoryEvaluator | None = None,
                 tasks: TaskManager | None = None, journal: ExecutionJournalPort | None = None,
                 log: ExecutionLog | None = None, execution_guard: Callable[[str], None] | None = None,
                 scheduling_ready: Callable[[SchedulingService], None] | None = None,
                 companion_runtime: CompanionPort | None = None,
                 companion_unavailable: bool = False) -> AgentCore:
    settings = load_config() if config is None else config
    if not isinstance(settings, AppConfig):
        raise ConfigError("config must be an AppConfig")
    llm: LLMProvider
    if settings.llm.provider == "offline":
        llm = OfflineLLMProvider()
    elif settings.llm.ready:
        llm = OpenAILLMProvider(settings.llm)
    else:
        llm = UnavailableLLMProvider()
    selected_planner = planner if planner is not None else LLMPlanner(llm, max_tool_steps=settings.agent.max_tool_steps)
    sandbox = WorkspaceSandbox(settings.sandbox.workspace_dir,
                               max_file_bytes=settings.sandbox.max_file_bytes)
    settings.storage.data_dir.mkdir(parents=True, exist_ok=True)
    sandbox.workspace_dir.mkdir(parents=True, exist_ok=True)
    execution_log = log if log is not None else JsonlExecutionLog(settings.storage.data_dir / "execution.jsonl")
    with ExitStack() as resources:
        companion = companion_runtime
        if companion is None and not companion_unavailable:
            try:
                # Low-level factory uses isolated, process-local expression state.
                companion = CompanionRuntime(timezone=settings.proactive.timezone)
                resources.callback(companion.close)
            except Exception:
                companion_unavailable = True
        repository = SQLiteMemoryRepository(settings.storage.data_dir / "memory.sqlite3")
        resources.callback(repository.close)
        startup_warnings: tuple[str, ...] = ()
        selected_embedding = embedding
        if selected_embedding is None and settings.memory.embedding_provider == "fastembed":
            try:
                selected_embedding = FastEmbedProvider(cache_dir=settings.memory.model_cache_dir)
                resources.callback(selected_embedding.close)
            except Exception:
                startup_warnings = ("Semantic model unavailable; using lexical retrieval (no automatic download)",)
        retriever = MemoryRetriever(repository, embedding=selected_embedding,
                                   cloud=settings.llm.is_cloud,
                                   max_bytes=settings.memory.max_context_bytes,
                                   semantic_threshold=settings.memory.semantic_threshold,
                                   startup_warnings=startup_warnings)
        evaluator = memory_evaluator
        if evaluator is None and settings.memory.mode != "paused":
            evaluation_llm: LLMProvider = llm
            if settings.llm.supported and settings.llm.ready:
                evaluation_llm = OpenAILLMProvider(settings.llm,
                    timeout_seconds=settings.memory.evaluation_timeout_seconds,
                    max_output_tokens=settings.memory.evaluation_max_output_tokens)
            evaluator = LLMMemoryEvaluator(evaluation_llm, max_candidates=settings.memory.max_candidates)
        memory = MemoryCoordinator(repository, retriever=retriever, evaluator=evaluator,
                                   mode=settings.memory.mode, cloud=settings.llm.is_cloud)
        scheduling = SchedulingService(settings.storage.data_dir / "scheduling.sqlite3",
                                       execution_log=execution_log,
                                       poll_interval=settings.scheduling.poll_interval_seconds)
        resources.callback(scheduling.close)
        if scheduling_ready is not None:
            scheduling_ready(scheduling)
        task_manager = tasks if tasks is not None else InMemoryTaskManager()
        broker = None
        if sys.platform == "win32":
            from deskpal.sandbox.text import TextBroker
            from deskpal.tasks.models import TaskStatus

            def cancelled(identity: str) -> bool:
                task = task_manager.get(identity)
                return task is not None and (task.cancel_requested or task.status == TaskStatus.CANCELLED)

            broker = TextBroker(sandbox, cancelled)
            resources.callback(broker.stop)
        tools = BuiltinToolManager(sandbox, execution_log=execution_log, text_broker=broker)
        tools.register_builtin()
        for tool in (*calendar_tools(scheduling), *timer_tools(scheduling)):
            tools.register_plugin_tool(SCHEDULE, tool)
        file_tools: tuple[Tool, ...] = (DocumentSearchTool(sandbox), DocumentClassifyTool(sandbox),
            DocumentCopyTool(sandbox), DocumentMoveTool(sandbox), DocumentDeleteTool(sandbox))
        for tool in file_tools:
            tools.register_plugin_tool(FILES, tool)
        tools.register_plugin_tool(SCREEN, ScreenshotCaptureTool(
            sandbox, backend=screenshot_backend, max_pixels=settings.screenshot.max_pixels))
        scheduling.start()
        owned = resources
        agent = AgentCore(llm=llm, planner=selected_planner,
                         tasks=task_manager, memory=memory,
                         tools=tools, workspace_dir=sandbox.workspace_dir,
                         max_tool_steps=settings.agent.max_tool_steps, execution_log=execution_log,
                         on_close=lambda: owned.close(), memory_runtime=memory,
                         journal=journal, execution_guard=execution_guard,
                         companion_runtime=companion,
                         companion_cloud=settings.llm.is_cloud,
                         companion_unavailable=companion_unavailable)
        # Transfer ownership only after every constructor/start has succeeded.
        owned = resources.pop_all()
        return agent


def create_application(config: AppConfig | None = None, *, planner: Planner | None = None,
                       screenshot_backend: ScreenshotBackend | None = None,
                       embedding: EmbeddingProvider | None = None,
                       memory_evaluator: MemoryEvaluator | None = None) -> "ApplicationService":
    """Own one data directory, one durable queue, and all dependent resources."""
    from deskpal.goals import GoalManager
    from deskpal.proactive import LocalRuleEngine, ProposalManager
    from deskpal.workflow import ExecutionJournal, PersistentTaskManager, WorkflowStore
    from .audit import WorkflowExecutionLog
    from .instance import InstanceLock
    from .service import ApplicationService

    settings = load_config() if config is None else config
    if not isinstance(settings, AppConfig):
        raise ConfigError("config must be an AppConfig")
    with ExitStack() as resources:
        # Keep the original application root locked across every selected
        # profile. Selection and maintenance use this same ownership gate.
        from .profiles import resolve_profile_config
        instance = InstanceLock(settings.storage.data_dir).acquire()
        resources.callback(instance.release)
        settings = resolve_profile_config(settings, initialize=True)
        if settings.storage.data_dir.resolve() != instance.data_dir:
            profile_instance = InstanceLock(settings.storage.data_dir).acquire()
            resources.callback(profile_instance.release)
            instance_data_dir = profile_instance.data_dir
        else:
            instance_data_dir = instance.data_dir
        from deskpal.maintenance.archives import assert_restore_ready
        assert_restore_ready(instance_data_dir)
        check_profile_versions(instance_data_dir)
        companion: CompanionPort | None = None
        companion_unavailable = False
        # A damaged profile must fail opening as a whole. Do not silently run
        # three stores while losing the selected character's persistent state.
        companion = CompanionRuntime(instance_data_dir / "companion.sqlite3", timezone=settings.proactive.timezone)
        resources.callback(companion.close)
        limits = settings.workflow
        store = WorkflowStore(instance_data_dir / "workflow.sqlite3", queue_capacity=limits.queue_capacity,
                              request_max_bytes=limits.request_max_bytes, plan_max_bytes=limits.plan_max_bytes,
                              result_max_bytes=limits.result_max_bytes)
        resources.callback(store.close)
        tasks, journal = PersistentTaskManager(store), ExecutionJournal(store)
        goals = GoalManager(store)
        application: list[ApplicationService] = []
        scheduling: list[SchedulingService] = []
        core = _create_core(settings, planner=planner, screenshot_backend=screenshot_backend,
                            embedding=embedding, memory_evaluator=memory_evaluator,
                            tasks=tasks, journal=journal, log=WorkflowExecutionLog(store),
                            execution_guard=lambda task_id: application[0].execution_guard(task_id),
                            scheduling_ready=scheduling.append,
                            companion_runtime=companion, companion_unavailable=companion_unavailable)
        resources.callback(core.close)
        proposals = ProposalManager(store, goals, tasks, scheduling=scheduling[0])
        rules = LocalRuleEngine(store, goals, proposals, scheduling[0], settings.proactive)
        owned = resources
        service = ApplicationService(config=settings, core=core, store=store, tasks=tasks, journal=journal,
            scheduling=scheduling[0], goals=goals, proposals=proposals, rules=rules,
            audit_sink=JsonlExecutionLog(instance_data_dir / "execution.jsonl"),
            release_resources=lambda: owned.close())
        application.append(service)
        service.start()
        owned = resources.pop_all()
        return service
