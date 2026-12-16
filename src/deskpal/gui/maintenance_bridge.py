"""可独立启动的维护和档案后台。"""
from collections.abc import Callable, Mapping
import json
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from typing import Any, Protocol
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot


class MaintenancePort(Protocol):
    def execute(self, operation: str, parameters: Mapping[str, Any]) -> dict[str, Any]: ...


def maintenance_factory(path: Path, cancelled: Callable[[], bool], *,
                        provider_override: str | None = None) -> MaintenancePort:
    from deskpal.maintenance.service import MaintenanceService
    return MaintenanceService(path, cancelled=cancelled, provider_override=provider_override)


class MaintenanceBridge(QObject):
    """At most one outstanding command/result; Qt widgets never enter the worker."""

    reply = Signal(object)
    stopped = Signal()
    _wake = Signal()

    def __init__(self, path: Path, *, factory: Callable[[Path, Callable[[], bool]], MaintenancePort]
                 = maintenance_factory, provider_override: str | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._path = path
        self._factory = factory
        self._provider_override = provider_override
        self._commands: Queue[Any] = Queue(1)
        self._results: Queue[dict[str, Any]] = Queue(1)
        self._cancel = Event()
        self._closing = False
        self._active: str | None = None
        self._thread: Thread | None = None
        self._reported_stopped = False
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._drain)
        self._wake.connect(self._drain, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._active is not None

    @property
    def config_path(self) -> Path:
        return self._path

    def send(self, operation: str, parameters: dict[str, Any] | None = None,
             *, generation: int = 0) -> str:
        if parameters is not None and "credential_secret" in parameters:
            raise ValueError("Use the dedicated sensitive configuration channel")
        return self._submit(operation, parameters, generation=generation)

    def send_sensitive(self, operation: str, parameters: dict[str, Any], *,
                       credential_secret: str | None = None, generation: int = 0) -> str:
        """One-shot in-memory delivery; never hash, serialize or cache the secret."""
        if operation not in {"setup_save", "setup_repair"} or "credential_secret" in parameters:
            raise ValueError("Invalid sensitive operation")
        if credential_secret is not None:
            from deskpal.credentials import WindowsCredentialStore
            WindowsCredentialStore.validate_secret(credential_secret)
        return self._submit(operation, parameters, generation=generation, credential_secret=credential_secret)

    def _submit(self, operation: str, parameters: dict[str, Any] | None = None,
                *, generation: int = 0, credential_secret: str | None = None) -> str:
        if self._closing or self.busy:
            raise RuntimeError("maintenance unavailable")
        # A JSON copy bounds input and prevents later edits to the command.
        encoded = json.dumps(parameters or {}, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > 65536:
            raise ValueError("maintenance command too large")
        request_id = str(uuid4())
        self._active = request_id
        payload = json.loads(encoded)
        if credential_secret is not None:
            payload["credential_secret"] = credential_secret
        self._commands.put_nowait((request_id, operation, payload, generation))
        if self._thread is None:
            self._thread = Thread(target=self._run, name="deskpal-maintenance", daemon=False)
            self._thread.start()
        return request_id

    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._cancel.set()
        if not self.busy and self._thread is not None:
            self._commands.put_nowait(None)
        self._timer.start()
        self._drain()

    def _run(self) -> None:
        service: MaintenancePort | None = None
        try:
            while not self._cancel.is_set():
                command = self._commands.get()
                if command is None or self._cancel.is_set():
                    break
                request_id, operation, parameters, generation = command
                envelope: dict[str, Any] = dict(request_id=request_id, operation=operation,
                                                generation=generation)
                try:
                    if service is None:
                        if self._factory is maintenance_factory:
                            service = maintenance_factory(self._path, self._cancel.is_set,
                                                          provider_override=self._provider_override)
                        else:
                            service = self._factory(self._path, self._cancel.is_set)
                    data = service.execute(operation, parameters)
                    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
                    if len(encoded.encode("utf-8")) > 262144:
                        raise ValueError("maintenance result too large")
                    envelope.update(ok=True, data=json.loads(encoded))
                except Exception as exc:
                    from deskpal.maintenance.service import safe_error
                    envelope.update(ok=False, error=safe_error(exc))
                finally:
                    # Do not retain submitted credentials while waiting for another command.
                    parameters.clear()
                    command = None
                self._results.put_nowait(envelope)
                self._wake.emit()
        finally:
            self._wake.emit()

    @Slot()
    def _drain(self) -> None:
        try:
            envelope = self._results.get_nowait()
        except Empty:
            envelope = None
        if envelope is not None:
            self._active = None
            if not self._closing:
                self.reply.emit(envelope)
        if self._closing:
            if self._thread is not None and self._thread.is_alive():
                return
            self._active = None
            # A stop requested before worker entry may leave an unconsumed command.
            try:
                abandoned = self._commands.get_nowait()
                if abandoned is not None:
                    abandoned[2].clear()
            except Empty:
                pass
            self._timer.stop()
            if not self._reported_stopped:
                self._reported_stopped = True
                self.stopped.emit()


def profile_bridge(path: Path, *, parent: Any = None,
                   provider_override: str | None = None) -> MaintenanceBridge:
    # Import and service construction both happen on the worker, never Qt's thread.
    def factory(config_path: Path, cancelled: Any) -> Any:
        from deskpal.application.profiles import ProfileService
        return ProfileService(config_path, cancelled=cancelled,
                              provider_override=provider_override)
    return MaintenanceBridge(path, factory=factory, parent=parent)
