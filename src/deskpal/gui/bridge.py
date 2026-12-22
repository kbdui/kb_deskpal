"""Bounded Qt/application boundary; the existing dispatcher alone executes Core.

Qt never owns a database connection or waits for a service call. The command,
read and control lanes are bounded and owned until shutdown has actually ended.
"""

from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
import json
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, RLock, Thread
from typing import Any, Protocol
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Qt, Signal, Slot

from deskpal.application.service import ApplicationService


class DesktopPort(Protocol):
    def execute(self, operation: str, parameters: Mapping[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class _Command:
    request_id: str
    operation: str
    parameters: dict[str, Any]
    generation: int
    privacy_epoch: int
    guard: Callable[[], bool] | None = None


READ_OPERATIONS = frozenset({"attentions", "notification_policy", "conversation_task_location", "schedule_items", "task_review", "task_updates", "command_status", "conversation_list", "conversation_timeline", "conversation_item", "conversation_cleanup_status", "appearance_snapshot", "tools_catalog", "tool_detail", "plugins_catalog", "plugin_page", "reminder_feed", "reminder_detail", "tasks", "task", "memories", "goals", "goal", "milestones",
                             "bindings", "proposals", "proposal", "settings", "notification_feed",
                             "notification_validate", "presentation", "companion",
                             "conversation_snapshot", "interaction_snapshot", "cleanup_status", "learning_records", "workspace_status",
                             "proactive_activity", "reflection_settings", "model_connection_settings", "role_profiles",
                             "workspace_chart_preview"})
CONTROL_OPERATIONS = frozenset({"task_pause", "task_continue", "notification_control", "notification_quiet", "task_append_requirement", "task_answer", "conversation_clear", "conversation_delete", "cancel", "reject_tools", "diagnostics", "request_forget", "attention_end", "character_goal_control"})
PRIVACY_ACTIONS = frozenset({"forget", "correct", "accept", "reject"})
MAX_PENDING = 32
MAX_PARAMETERS_BYTES = 131072
MAX_REPLY_BYTES = 4194304


def _error(exc: Exception) -> dict[str, str]:
    """Exceptions can contain user text or credentials; expose classified errors only."""
    from deskpal.assets.models import AssetError
    from deskpal.maintenance.errors import MaintenanceError
    if isinstance(exc, (AssetError, MaintenanceError)):
        return {"code": exc.code, "message": exc.message}
    from deskpal.conversation.uploads import UploadError
    if isinstance(exc, UploadError):
        return {"code": "Rejected", "message": str(exc)}
    kind = type(exc).__name__
    if kind == "QueueFull":
        return {"code": "QueueFull", "message": "任务队列已满，请稍后重试。"}
    if kind == "WorkflowBlocked":
        return {"code": "Blocked", "message": "来源、计划或清理状态已变化，请重新审核。"}
    if "Conflict" in kind or "Revision" in kind:
        return {"code": "Conflict", "message": "记录版本已变化，请重新加载。"}
    if isinstance(exc, KeyError):
        return {"code": "NotFound", "message": "记录不存在或已被清理。"}
    if isinstance(exc, RuntimeError):
        return {"code": "Busy", "message": "后端忙碌或正在关闭；操作未受理，请稍后重新审核。"}
    if isinstance(exc, (ValueError, TypeError)):
        return {"code": "Rejected", "message": "参数、版本或操作状态无效；操作未受理。"}
    return {"code": "BackendError", "message": "本地操作失败，请检查诊断并重试。"}


class ApplicationBridge(QObject):
    state_changed = Signal(str)
    reply = Signal(object)
    privacy_changed = Signal(int)
    image_reply = Signal(object)
    _delivery_wakeup = Signal()

    def __init__(self, factory: Callable[[], ApplicationService], *,
                 facade_factory: Callable[[ApplicationService], DesktopPort] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._factory = factory
        if facade_factory is None:
            from deskpal.application.desktop import DesktopFacade
            facade_factory = DesktopFacade
        self._facade_factory = facade_factory
        self._app: ApplicationService | None = None
        self._facade: DesktopPort | None = None
        self._state = "Initializing"
        self._startup_error: dict[str, Any] | None = None
        self._epoch = 0
        self._lock = RLock()
        self._commands: Queue[_Command] = Queue(MAX_PENDING)
        self._reads: Queue[_Command] = Queue(MAX_PENDING)
        self._images: Queue[_Command] = Queue(7)
        self._image_pending: dict[str, _Command] = {}
        self._image_outbox: deque[dict[str, Any]] = deque()
        self._controls: Queue[_Command] = Queue(MAX_PENDING)
        self._pending: dict[str, _Command] = {}
        self._read_keys: dict[str, str] = {}
        self._closing = Event()
        self._stopped = Event()
        self._initialized = Event()
        self._inflight = 0
        self._threads: list[Thread] = []
        self._outbox: deque[tuple[dict[str, Any], int]] = deque()
        self._outbox_bytes = 0
        self._shutdown_started = False
        self._wake_posted = False
        self._remote_waiters: dict[str, Future[dict[str, Any]]] = {}
        self._remote_generation = 0
        self._mobile_path: Path | None = None
        self._workspace_config_path: Path | None = None
        self._mobile_names: dict[str, str] = {}
        self._mobile: Any = None
        self._delivery_timer = QTimer(self)
        self._delivery_timer.setInterval(50)
        self._delivery_timer.timeout.connect(self._drain)
        self._delivery_wakeup.connect(self._drain, Qt.ConnectionType.QueuedConnection)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def startup_error(self) -> dict[str, Any] | None:
        """Sanitized startup reason survives shutdown's ordinary-reply barrier."""
        with self._lock:
            return dict(self._startup_error) if self._startup_error is not None else None

    @property
    def privacy_epoch(self) -> int:
        with self._lock:
            return self._epoch

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def _set_state(self, state: str) -> None:
        with self._lock:
            if self._closing.is_set() and state in {"Ready", "CleanupBlocked", "StartupFailed"}:
                return
            if self._state == state:
                return
            self._state = state
        self.state_changed.emit(state)

    def start(self) -> None:
        """Called once from the GUI thread; factory execution remains in the background."""
        with self._lock:
            if self._threads or self._stopped.is_set():
                return
            self._threads = [Thread(target=self._initialize, name="deskpal-gui-commands", daemon=True),
                             Thread(target=self._read_loop, name="deskpal-gui-reads", daemon=True),
                             Thread(target=self._control_loop, name="deskpal-gui-control", daemon=True),
                             Thread(target=self._image_loop, name="deskpal-gui-images", daemon=True)]
            for thread in self._threads:
                thread.start()

    def _initialize(self) -> None:
        try:
            app = self._factory()
            # Even a late result after a user closes the startup screen is owned.
            self._app = app
            configure = getattr(app, "configure_asset_decoder", None)
            if configure is not None:
                from .asset_decoder import QtAssetDecoder
                configure(QtAssetDecoder())
            self._facade = self._facade_factory(app)
            if self._mobile_path is not None and self._mobile_path.exists() and not self._closing.is_set():
                from deskpal.mobile.server import MobileRuntime
                try:
                    self._mobile = MobileRuntime(self.call_remote, self._mobile_path, self._mobile_names)
                    self._mobile.restore()
                except Exception:
                    # 可选网络入口损坏不能阻止用户打开桌面、备份角色或修复配置。
                    if self._mobile is not None:
                        self._mobile.stop()
                    self._mobile = None
            if not self._closing.is_set():
                blocked = bool(app.diagnostics().get("cleanup_pending"))
                self._set_state("CleanupBlocked" if blocked else "Ready")
        except Exception as exc:
            from deskpal.maintenance.service import safe_error
            with self._lock:
                self._startup_error = safe_error(exc)
            self._set_state("StartupFailed" if not self._closing.is_set() else "Closing")
            self._deliver({"request_id": "startup", "operation": "startup", "generation": 0,
                             "privacy_epoch": self.privacy_epoch, "ok": False,
                             "error": self.startup_error})
        finally:
            self._initialized.set()
        self._loop(self._commands)

    def configure_mobile(self, path: Path, names: dict[str, str]) -> None:
        """只在 start 前配置；授权库属于应用，不能随角色备份导出。"""
        if self._threads:
            raise RuntimeError("Configure mobile before starting the backend")
        self._mobile_path, self._mobile_names = path, dict(names)

    def configure_workspace(self, path: Path) -> None:
        if self._threads:
            raise RuntimeError("Configure workspace before starting the backend")
        self._workspace_config_path = path

    def update_mobile_names(self, names: dict[str, str]) -> None:
        self._mobile_names = dict(names)
        if self._mobile is not None:
            self._mobile.names = dict(names)

    def call_remote(self, operation: str, parameters: dict[str, Any], guard: Callable[[], bool]) -> dict[str, Any]:
        """HTTP 工作线程等待自己的回执，不等待模型，也不依赖 Qt 事件循环。"""
        from deskpal.application.client import FIELDS
        if operation not in FIELDS:
            raise ValueError("Unsupported remote operation")
        future: Future[dict[str, Any]] = Future()
        with self._lock:
            self._remote_generation -= 1
            self.send(operation, parameters, generation=self._remote_generation,
                      _response=future, _guard=guard)
        return future.result(timeout=15)

    def send(self, operation: str, parameters: dict[str, Any] | None = None, *, generation: int = 0,
             _response: Future[dict[str, Any]] | None = None, _guard: Callable[[], bool] | None = None) -> str:
        """Return a receipt ID immediately. Busy/rejected requests also get an async reply."""
        request_id = str(uuid4())
        with self._lock:
            if len(self._outbox) >= MAX_PENDING * 2:
                raise BufferError("GUI delivery capacity reached; consume replies before submitting")
            if _response is not None:
                self._remote_waiters[request_id] = _response
        if operation == "diagnostics" and (not self._initialized.is_set() or self.state == "StartupFailed"):
            self._deliver({"request_id": request_id, "operation": operation, "generation": generation,
                "privacy_epoch": self.privacy_epoch, "ok": True,
                "data": {"lifecycle": self.state, "backend_initialized": self._initialized.is_set(),
                         "pending_commands": self.pending_count}})
            return request_id
        try:
            params = dict(parameters or {})
            files = params.pop("uploads", ()) if operation in {"submit", "task_answer"} else ()
            serialized = json.dumps(params, ensure_ascii=False, allow_nan=False)
            if len(serialized.encode("utf-8")) > MAX_PARAMETERS_BYTES:
                raise ValueError("Command too large")
            copied: dict[str, Any] = json.loads(serialized)
            if files:
                from deskpal.conversation.uploads import validate
                validate(files)
                copied["uploads"] = files
        except (TypeError, ValueError, UnicodeError):
            self._reject(request_id, operation, generation, "Rejected", "请求参数无效或过大。")
            return request_id
        with self._lock:
            if ((self._closing.is_set() and operation not in CONTROL_OPERATIONS)
                    or self._state not in {"Ready", "CleanupBlocked", "Closing"}):
                self._reject(request_id, operation, generation, "Busy", "应用尚未就绪或正在关闭。")
                return request_id
            if self._state == "CleanupBlocked" and operation not in {"diagnostics", "retry_cleanup", "cleanup_status", "request_forget"}:
                self._reject(request_id, operation, generation, "CleanupBlocked", "记忆清理未完成，请重试清理。")
                return request_id
            if len(self._pending) >= MAX_PENDING:
                self._reject(request_id, operation, generation, "QueueFull", "界面请求队列已满。")
                return request_id
            read_key = ""
            if operation in READ_OPERATIONS:
                read_key = operation + ":" + serialized
                existing = self._read_keys.get(read_key)
                if existing is not None:
                    # A new generation is distinct: its caller must receive its own receipt.
                    previous = self._pending.get(existing)
                    if previous is not None and previous.generation == generation and previous.privacy_epoch == self._epoch:
                        return existing
            if operation in {"request_forget", "conversation_clear", "conversation_delete"} or (operation == "memory" and copied.get("action") in PRIVACY_ACTIONS):
                self._epoch += 1
                self._invalidate_remote()
                self._outbox.clear()
                self._outbox_bytes = 0
                self._pending.clear()
                self._read_keys.clear()
                self._image_outbox.clear()
                self._image_pending.clear()
                self.privacy_changed.emit(self._epoch)
            command = _Command(request_id, operation, copied, generation, self._epoch, _guard)
            self._pending[request_id] = command
            if read_key:
                self._read_keys[read_key] = request_id
            # A connection probe may wait on the network. Keep both chat and GUI reads responsive.
            if operation == "model_connection_test":
                if any(c.operation == operation and c is not command for c in self._pending.values()):
                    self._finish(command)
                    self._reject(request_id, operation, generation, "Busy", "正在测试连接。")
                else:
                    Thread(target=self._run, args=(command,), name="deskpal-model-probe", daemon=True).start()
                return request_id
            lane = self._controls if operation in CONTROL_OPERATIONS else self._reads if operation in READ_OPERATIONS else self._commands
            try:
                lane.put_nowait(command)
            except Full:
                self._finish(command)
                self._reject(request_id, operation, generation, "QueueFull", "界面请求队列已满。")
        return request_id

    def _reject(self, request_id: str, operation: str, generation: int, code: str, message: str) -> None:
        value = {"request_id": request_id, "operation": operation, "generation": generation,
                 "privacy_epoch": self.privacy_epoch, "ok": False, "error": {"code": code, "message": message}}
        self._deliver(value)

    def _deliver(self, value: dict[str, Any]) -> None:
        """Workers never post an unbounded Qt signal per result/rejection."""
        with self._lock:
            remote = self._remote_waiters.pop(value["request_id"], None)
            if remote is not None:
                command = self._pending.get(value["request_id"])
                if command is not None:
                    self._finish(command)
                if value.get("privacy_epoch") != self._epoch or self._closing.is_set():
                    value = {"ok": False, "error": {"code": "Changed", "message": "后台或记录已变化，请重新连接。"}}
                remote.set_result(value)
                return
        size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        with self._lock:
            if len(self._outbox) >= MAX_PENDING * 3:
                raise BufferError("GUI delivery queue is full")
            # Reserve bounded metadata room for at most 96 small rejection receipts.
            if self._outbox_bytes + size > MAX_REPLY_BYTES * 2 - 65536:
                value.pop("data", None)
                value.update(ok=False, error={"code": "QueueFull", "message": "界面结果缓冲已满，请重新加载。"})
                size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            self._outbox.append((value, size))
            self._outbox_bytes += size
            if not self._wake_posted:
                self._wake_posted = True
                self._delivery_wakeup.emit()

    @Slot()
    def _drain(self) -> None:
        with self._lock:
            self._wake_posted = False
        if self._stopped.is_set() and not any(thread.is_alive() for thread in self._threads):
            # End delivery and publish Closed in the owning Qt thread, after all
            # Python workers stopped touching this QObject and its signals.
            self._delivery_timer.stop()
            self._set_state("Closed")
            return
        for _ in range(2):
            with self._lock:
                image_envelope = self._image_outbox.popleft() if self._image_outbox else None
                if image_envelope is not None:
                    self._image_pending.pop(image_envelope["request_id"], None)
            if image_envelope is not None and not self._closing.is_set() and image_envelope["privacy_epoch"] == self.privacy_epoch:
                self.image_reply.emit(image_envelope)
        for _ in range(8):
            with self._lock:
                if not self._outbox:
                    break
                envelope, size = self._outbox.popleft()
                self._outbox_bytes -= size
                command = self._pending.get(envelope["request_id"])
                if command is not None:
                    self._finish(command)
                valid = (envelope["privacy_epoch"] == self._epoch
                         and (not self._closing.is_set() or envelope["operation"] in CONTROL_OPERATIONS
                              or envelope["operation"] == "startup"))
            if valid:
                self.reply.emit(envelope)
        with self._lock:
            if (self._outbox or self._image_outbox) and not self._wake_posted:
                self._wake_posted = True
                self._delivery_wakeup.emit()

    def _finish(self, command: _Command) -> None:
        with self._lock:
            self._pending.pop(command.request_id, None)
            remote = self._remote_waiters.pop(command.request_id, None)
            if remote is not None:
                remote.set_result({"ok": False, "error": {"code": "Changed", "message": "请求已失效，请重新连接。"}})
            for key, value in tuple(self._read_keys.items()):
                if value == command.request_id:
                    del self._read_keys[key]

    def _run(self, command: _Command) -> None:
        with self._lock:
            if ((self._closing.is_set() and command.operation not in CONTROL_OPERATIONS)
                    or command.privacy_epoch != self._epoch):
                self._finish(command)
                return
            self._inflight += 1
        envelope: dict[str, Any] = {"request_id": command.request_id, "operation": command.operation,
                                   "generation": command.generation, "privacy_epoch": command.privacy_epoch}
        delivery_epoch = command.privacy_epoch
        try:
            facade = self._facade
            if facade is None:
                raise RuntimeError("Not ready")
            if command.guard is not None:
                from deskpal.application.client import ClientGateway
                if self._closing.is_set() or not command.guard():
                    raise RuntimeError("Remote access revoked")
                task_id = command.parameters.get("task_id")
                if (command.operation in {"task_append_requirement", "task_answer", "task_continue", "confirm", "reject_tools"}
                        and isinstance(task_id, str) and self._app is not None):
                    self._app.revoke_desktop_workspace_edit(task_id)
                data = ClientGateway(facade).execute(command.operation, command.parameters)
                if not command.guard():
                    raise RuntimeError("Remote access revoked")
            elif command.operation.startswith("mobile_"):
                if self._mobile is None and self._mobile_path is not None:
                    from deskpal.mobile.server import MobileRuntime
                    self._mobile = MobileRuntime(self.call_remote, self._mobile_path, self._mobile_names)
                if self._mobile is None:
                    raise RuntimeError("Mobile access unavailable")
                data = self._mobile.local(command.operation, command.parameters)
                if self._closing.is_set():
                    self._mobile.reject_new()
            elif command.operation in {"workspace_status", "workspace_save", "workspace_edit_save"}:
                data = self._workspace_command(command.operation, command.parameters)
            elif command.operation == "model_connection_test":
                from deskpal.llm.providers import verify_connection
                if self._app is None or command.parameters != {"confirm": True}:
                    raise ValueError("Invalid connection test")
                data = {"verified": verify_connection(self._app.config.llm)}
            elif command.operation in {"model_connection_settings", "role_profiles"}:
                data = self._settings_snapshot(command.operation, command.parameters)
            elif command.operation in {"workspace_attachment_path", "workspace_chart_preview"}:
                if self._app is None or set(command.parameters) != {"conversation_id", "item_id", "attachment_id"}:
                    raise ValueError("Invalid workspace attachment lookup")
                lookup = (self._app.workspace_chart_preview if command.operation == "workspace_chart_preview"
                          else self._app.workspace_attachment_path)
                data = lookup(**command.parameters)
            else:
                operation = "desktop_submit" if command.operation == "submit" else command.operation
                data = facade.execute(operation, command.parameters)
            serialized = json.dumps(data, ensure_ascii=False, allow_nan=False)
            if len(serialized.encode("utf-8")) > MAX_REPLY_BYTES:
                raise ValueError("Reply exceeds the view budget")
            envelope.update(ok=True, data=json.loads(serialized))
            if command.operation == "interaction_command" and data.get("privacy_invalidated") is True:
                with self._lock:
                    if command.privacy_epoch == self._epoch:
                        self._epoch += 1
                        self._invalidate_remote()
                        delivery_epoch = self._epoch
                        envelope["privacy_epoch"] = delivery_epoch
                        self._outbox.clear(); self._outbox_bytes = 0
                        self._image_outbox.clear(); self._image_pending.clear()
                        self._pending = {key: item for key, item in self._pending.items() if item.privacy_epoch == delivery_epoch}
                        self._read_keys.clear()
                        # The command's own receipt crosses this barrier only as
                        # a new-epoch acknowledgement; all prior reads expire.
                        self.privacy_changed.emit(delivery_epoch)
            if command.operation == "retry_cleanup":
                assert self._app is not None
                self._set_state("CleanupBlocked" if self._app.diagnostics().get("cleanup_pending") else "Ready")
            elif command.operation in {"memory", "request_forget", "cleanup_status"} and self._app is not None:
                pending = (data.get("status") in {"Pending", "AcceptedPending"}
                           or data.get("blocked") is True or data.get("cleanup_pending") is True
                           or bool(self._app.diagnostics().get("cleanup_pending")))
                if pending:
                    self._set_state("CleanupBlocked")
                elif command.operation in {"request_forget", "cleanup_status"} and self.state == "CleanupBlocked":
                    self._set_state("Ready")
        except Exception as exc:
            envelope.update(ok=False, error=_error(exc))
        finally:
            with self._lock:
                self._inflight -= 1
        with self._lock:
            if ((not self._closing.is_set() or command.operation in CONTROL_OPERATIONS)
                    and delivery_epoch == self._epoch):
                self._deliver(envelope)
            else:
                self._finish(command)

    def _settings_snapshot(self, operation: str, parameters: dict[str, Any]) -> dict[str, Any]:
        if self._app is None or self._workspace_config_path is None or parameters:
            raise ValueError("Settings snapshot is unavailable")
        if operation == "role_profiles":
            from deskpal.application.profiles import ProfileService
            return ProfileService(self._workspace_config_path).execute("profile_list", {})
        from deskpal.maintenance.setup import SetupService, connection_summary
        status = SetupService(self._workspace_config_path).inspect()
        return connection_summary(status, self._app.config.llm)

    def _workspace_command(self, operation: str, parameters: dict[str, Any]) -> dict[str, Any]:
        # This is a desktop-only command, outside the model and mobile gateways.
        if self._app is None or self._workspace_config_path is None:
            raise RuntimeError("Workspace configuration is unavailable")
        from deskpal.maintenance.setup import SetupService

        active = self._app.core.workspace_dir
        setup = SetupService(self._workspace_config_path)
        if operation == "workspace_status" and not parameters:
            return {**setup.workspace_status(active), **self._app.workspace_edit_settings()}
        if operation == "workspace_edit_save" and set(parameters) == {"enabled", "expected_revision"}:
            status = setup.workspace_status(active)
            if parameters["enabled"] is True and status["restart_required"]:
                raise ValueError("Restart before enabling automatic edits in the new workspace")
            return {**status, **self._app.set_workspace_edit(parameters["enabled"], parameters["expected_revision"])}
        if (operation == "workspace_save" and set(parameters) == {"path", "expected_revision"}
                and all(isinstance(value, str) for value in parameters.values())):
            status = setup.save_workspace(parameters["path"], expected_revision=parameters["expected_revision"], active=active)
            edit = self._app.workspace_edit_settings()
            if status["restart_required"] and edit["auto_edit_enabled"]:
                edit = self._app.set_workspace_edit(False, edit["auto_edit_revision"])
            return {**status, **edit}
        raise ValueError("Invalid workspace configuration command")

    def _loop(self, lane: Queue[_Command]) -> None:
        while not self._stopped.is_set():
            try:
                command = lane.get(timeout=0.1)
            except Empty:
                continue
            try:
                self._run(command)
            finally:
                lane.task_done()

    def _read_loop(self) -> None:
        self._initialized.wait()
        self._loop(self._reads)

    def shutdown(self) -> None:
        """The main window stays alive until Closed, including startup/close timeout."""
        self._closing.set()
        if self._mobile is not None:
            self._mobile.reject_new()
        with self._lock:
            self._invalidate_remote()
        self._set_state("Closing")
        self.privacy_changed.emit(self.privacy_epoch)
        # Only closing needs a short poll to observe all worker threads exiting.
        # During ordinary idle, a single coalesced queued wake handles delivery.
        self._delivery_timer.start()
        if not self._threads:
            self._stopped.set()
            self._delivery_timer.stop()
            self._set_state("Closed")

    def _control_loop(self) -> None:
        while not self._stopped.is_set():
            if self._closing.is_set() and self._initialized.is_set():
                if self._app is not None and not self._shutdown_started:
                    try:
                        if self._mobile is not None:
                            self._mobile.stop()
                        self._app.begin_shutdown()
                    except Exception:
                        self._stopped.wait(0.2)
                        continue
                    self._shutdown_started = True
                try:
                    control = self._controls.get_nowait()
                except Empty:
                    pass
                else:
                    try:
                        self._run(control)
                    finally:
                        self._controls.task_done()
                with self._lock:
                    inflight = self._inflight
                if inflight:
                    self._stopped.wait(0.05)
                    continue
                try:
                    # 开启监听可能与关闭请求交错；等所有本地命令退出后再次
                    # 关停，避免迟到的 mobile_enable 留下一条无人管理的监听器。
                    if self._mobile is not None:
                        self._mobile.stop()
                    done = self._app is None or self._app.close(timeout=0.2)
                except Exception:
                    done = False
                if done:
                    self._stopped.set()
                    with self._lock:
                        self._pending.clear()
                        self._image_pending.clear()
                        self._image_outbox.clear()
                        self._read_keys.clear()
                        self._outbox.clear()
                        self._outbox_bytes = 0
                        for lane in (self._commands, self._reads, self._controls, self._images):
                            while True:
                                try:
                                    lane.get_nowait()
                                except Empty:
                                    break
                                else:
                                    lane.task_done()
                    return
                self._stopped.wait(0.2)
                continue
            try:
                command = self._controls.get(timeout=0.1)
            except Empty:
                continue
            try:
                self._run(command)
            finally:
                self._controls.task_done()

    def _invalidate_remote(self) -> None:
        """调用方持有 _lock；解除 HTTP 等待后，旧命令仍受 epoch/guard 检查。"""
        for future in self._remote_waiters.values():
            future.set_result({"ok": False, "error": {"code": "Changed", "message": "后台或记录已变化，请重新连接。"}})
        self._remote_waiters.clear()

    def send_image(self, operation: str, parameters: dict[str, Any], generation: int = 0) -> str:
        """Dedicated bounded binary lane. Only the receiving GUI creates QPixmap."""
        if operation not in {"asset_preview", "chat_upload"}:
            raise ValueError("Unsupported image operation")
        copied = json.loads(json.dumps(parameters, allow_nan=False))
        fields = {"conversation", "item", "identity"} if operation == "chat_upload" else {"token", "asset_id", "max_edge"}
        if set(copied) - fields or len(json.dumps(copied)) > 4096:
            raise ValueError("Invalid preview parameters")
        with self._lock:
            if self._closing.is_set() or self._state != "Ready" or len(self._image_pending) >= 7:
                raise BufferError("Image lane unavailable")
            command = _Command(str(uuid4()), operation, copied, generation, self._epoch)
            self._images.put_nowait(command)
            self._image_pending[command.request_id] = command
            return command.request_id

    def _image_loop(self) -> None:
        self._initialized.wait()
        while not self._stopped.is_set():
            try:
                command = self._images.get(timeout=0.1)
            except Empty:
                continue
            try:
                with self._lock:
                    if self._closing.is_set() or command.privacy_epoch != self._epoch:
                        self._image_pending.pop(command.request_id, None)
                        continue
                    self._inflight += 1
                envelope = {"request_id": command.request_id, "operation": command.operation,
                            "generation": command.generation, "privacy_epoch": command.privacy_epoch}
                try:
                    if self._app is None:
                        raise RuntimeError("Not ready")
                    if command.operation == "chat_upload":
                        from deskpal.conversation.uploads import lookup
                        with self._app.store.read_connection() as db:
                            file = lookup(db, **command.parameters)
                        envelope.update(ok=True, upload=file)
                    else:
                        preview = self._app.asset_preview(**command.parameters)
                        from dataclasses import asdict
                        value = asdict(preview) if not isinstance(preview, dict) else dict(preview)
                        if not isinstance(value.get("png"), bytes) or len(value["png"]) > 5 * 1024 * 1024:
                            raise ValueError("Invalid preview")
                        envelope.update(ok=True, image=value)
                except Exception as exc:
                    envelope.update(ok=False, error=_error(exc))
                finally:
                    with self._lock:
                        self._inflight -= 1
                with self._lock:
                    if not self._closing.is_set() and command.privacy_epoch == self._epoch and len(self._image_outbox) < 7:
                        self._image_outbox.append(envelope)
                        if not self._wake_posted:
                            self._wake_posted = True
                            self._delivery_wakeup.emit()
                    else:
                        self._image_pending.pop(command.request_id, None)
            finally:
                self._images.task_done()
