"""Switch between maintenance and desktop only after the previous owner settles."""

from collections.abc import Callable
from pathlib import Path
import sys
from typing import Any

from PySide6.QtCore import QObject, QTimer, Slot
from PySide6.QtWidgets import QApplication

from .host import DesktopHost
from .maintenance_bridge import MaintenanceBridge, profile_bridge
from .startup import StartupRegistration
from .studio_service import StudioMaintenanceWindow, StudioProfileWindow


class DesktopLauncher(QObject):
    def __init__(self, config_path: Path, factory: Callable[[], Any], *,
                 maintenance: bool = False, background: bool = False, host_factory: Callable[..., Any] = DesktopHost,
                 maintenance_provider_override: str | None = None,
                 bridge_factory: Callable[..., Any] = MaintenanceBridge,
                 window_factory: Callable[..., Any] = StudioMaintenanceWindow,
                 profile_bridge_factory: Callable[..., Any] = profile_bridge,
                 profile_window_factory: Callable[..., Any] = StudioProfileWindow,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.config_path = config_path
        self._factory = factory
        self._host_factory = host_factory
        self._bridge_factory = bridge_factory
        self._window_factory = window_factory
        self._profile_bridge_factory = profile_bridge_factory
        self._profile_window_factory = profile_window_factory
        self._initial_maintenance = maintenance
        self._initial_background = background and not maintenance
        self._maintenance_provider_override = maintenance_provider_override
        self.host: Any = None
        self.maintenance_window: Any = None
        self.profile_window: Any = None
        self._maintenance_pending = False
        self._profiles_pending = False
        self._profile_action = ""
        self._startup_failed = False
        self._startup_reason = ""
        self._settings_geometry: Any = None
        self._return_settings_tab: int | None = None
        self._settings_job: tuple[str, dict[str, Any], str] | None = None
        self._settings_worker: Any = None
        self._settings_ticket: str | None = None
        self._settings_feedback: tuple[str, str, bool] | None = None
        self._switch_fallback: str | None = None
        self._switch_rollback = False

    def start(self) -> None:
        if self._initial_background and not self.config_path.exists():
            QTimer.singleShot(0, self, self._quit)
        elif self._initial_maintenance or not self.config_path.exists():
            self._show_maintenance()
        else:
            self._start_host(background=self._initial_background)

    def _start_host(self, *, background: bool = False) -> None:
        if (self.host is not None or self.maintenance_window is not None or self.profile_window is not None
                or self._settings_worker is not None):
            return
        self.host = self._host_factory(self._factory, quit_on_closed=False, parent=self)
        configure_workspace = getattr(self.host.bridge, "configure_workspace", None)
        if configure_workspace is not None:
            configure_workspace(self.config_path)
        if QApplication.applicationName() == "Deskpal Explore":
            self.host.window.setWindowTitle("Deskpal · Explore")
        elif sys.platform == "win32" and hasattr(self.host.window, "startup_registration"):
            self.host.window.startup_registration = StartupRegistration(
                self.config_path, offline=self._maintenance_provider_override == "offline")
        self.host.finished.connect(self._host_finished)
        self.host.window.maintenance_requested.connect(self.request_maintenance)
        profiles_requested = getattr(self.host.window, "profiles_requested", None)
        if profiles_requested is not None:
            profiles_requested.connect(self.request_profiles)
        settings_requested = getattr(self.host.window, "settings_requested", None)
        if settings_requested is not None:
            settings_requested.connect(self.request_settings)
        if self._settings_feedback is not None and hasattr(self.host.window, 'settings_feedback'):
            setting, text, error = self._settings_feedback
            self.host.window.settings_feedback(setting, text, error=error)
            self._settings_feedback = None
        state_changed = getattr(self.host.bridge, "state_changed", None)
        if state_changed is not None:
            state_changed.connect(self._host_state)
        if background:
            self.host.start(visible=False)
        else:
            self.host.start()

    @Slot(str)
    def _host_state(self, state: str) -> None:
        if self.host is None or (self.sender() is not None and self.sender() is not self.host.bridge):
            return
        if state == "StartupFailed":
            if self._initial_background and not self.host.window.isVisible():
                self.host.bridge.shutdown()
                return
            if self._switch_fallback is not None:
                self._settings_job = ("profile_select", {"profile_id": self._switch_fallback}, "")
                self._switch_fallback = None
                self._switch_rollback = True
                self.host.window.settings_feedback("role", "无法打开新角色，正在返回原角色…", busy=True)
                self.host.bridge.shutdown()
                return
            # Failed startup still owns its worker until Closed; never launch a
            # maintenance instance against resources the old Host may retain.
            self._startup_failed = True
            error = getattr(self.host.bridge, "startup_error", None)
            self._startup_reason = str(error.get("message", "")) if isinstance(error, dict) else ""
            self.request_profiles()
        elif state == 'Ready':
            self._initial_background = False
            if self._return_settings_tab is None:
                return
            self._switch_fallback = None
            window = self.host.window
            if self._settings_geometry is not None:
                window.restoreGeometry(self._settings_geometry)
            if hasattr(window, 'show_settings'):
                window.show_settings(self._return_settings_tab)
            else:
                window.set_page(4)
                window.settings_page.tabs.setCurrentIndex(self._return_settings_tab)
            self._return_settings_tab = None

    def _remember_settings(self) -> None:
        window = self.host.window
        if hasattr(window, 'saveGeometry'):
            self._settings_geometry = window.saveGeometry()
        if hasattr(window, 'setting_index'):
            self._return_settings_tab = window.setting_index
        elif hasattr(window, 'settings_page'):
            self._return_settings_tab = window.settings_page.tabs.currentIndex()

    @Slot()
    def request_profiles(self) -> None:
        if self.host is None or self._maintenance_pending or self._profiles_pending or self._settings_job is not None:
            return
        self._profiles_pending = True
        self._profile_action = getattr(self.host.window, "profile_action", "")
        self._remember_settings()
        self.host.bridge.shutdown()

    @Slot()
    def request_maintenance(self) -> None:
        if self.host is None or self._maintenance_pending or self._profiles_pending or self._settings_job is not None:
            return
        self._maintenance_pending = True
        self._remember_settings()
        self.host.bridge.shutdown()

    @Slot(str, dict, str)
    def request_settings(self, operation: str, parameters: dict, secret: str) -> None:
        if (self.host is None or self._maintenance_pending or self._profiles_pending or self._settings_job is not None
                or operation not in {"setup_save", "profile_select", "profile_create", "profile_rename", "profile_delete",
                                     "profile_backup", "profile_restore"}):
            return
        arguments = dict(parameters)
        previous = arguments.pop("previous_profile", None)
        self._switch_fallback = previous if operation == "profile_select" and isinstance(previous, str) else None
        self._settings_job = operation, arguments, secret
        self._remember_settings()
        self.host.bridge.shutdown()

    @Slot()
    def _host_finished(self) -> None:
        # finished is emitted after bridge Closed AND the pet resources settle.
        previous = self.host
        self.host = None
        if previous is not None:
            previous.window.deleteLater()
            previous.deleteLater()
        if self._settings_job is not None:
            self._run_settings_job()
        elif self._profiles_pending:
            self._profiles_pending = False
            self._show_profiles()
        elif self._maintenance_pending:
            self._maintenance_pending = False
            self._show_maintenance()
        else:
            self._quit()

    def _run_settings_job(self) -> None:
        assert self._settings_job is not None
        operation, arguments, secret = self._settings_job
        self._settings_job = None
        factory = self._bridge_factory if operation == "setup_save" else self._profile_bridge_factory
        worker = factory(self.config_path, parent=self, provider_override=self._maintenance_provider_override)
        self._settings_worker = worker
        worker.reply.connect(self._settings_reply)
        worker.stopped.connect(self._settings_stopped)
        try:
            self._settings_ticket = (worker.send_sensitive(operation, arguments, credential_secret=secret)
                                     if secret else worker.send(operation, arguments))
        except (ValueError, RuntimeError, BufferError):
            self._finish_settings_job(operation, False, "无法保存设置，请重试。")

    @Slot(object)
    def _settings_reply(self, envelope: dict) -> None:
        if self.sender() is not self._settings_worker or envelope.get("request_id") != self._settings_ticket:
            return
        ok = envelope.get("ok") is True
        error = envelope.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        self._finish_settings_job(envelope["operation"], ok, message if isinstance(message, str) else "操作失败，请重试。")

    def _finish_settings_job(self, operation: str, ok: bool, error: str) -> None:
        setting = "model" if operation == "setup_save" else "data" if operation in {"profile_backup", "profile_restore"} else "role"
        messages = {"setup_save": "模型连接已保存并应用。", "profile_select": "角色已切换。", "profile_create": "角色已新建。",
                    "profile_rename": "角色档案已重命名。", "profile_delete": "角色档案已删除。",
                    "profile_backup": "备份已导出。", "profile_restore": "已从备份恢复为新角色。"}
        text = messages[operation] if ok else error
        if ok and operation == "setup_save" and self._maintenance_provider_override == "offline":
            text = "模型连接已保存。按正常方式启动后使用此连接。"
        if self._switch_rollback and ok:
            text = "无法打开新角色，已返回原角色。"
        self._settings_feedback = setting, text, not ok or self._switch_rollback
        self._switch_rollback = False
        if not ok:
            self._switch_fallback = None
        self._settings_worker.shutdown()

    @Slot()
    def _settings_stopped(self) -> None:
        worker = self._settings_worker
        if worker is None or self.sender() is not worker:
            return
        self._settings_worker = None
        self._settings_ticket = None
        worker.deleteLater()
        self._start_host()

    def _show_maintenance(self) -> None:
        if self.host is not None or self.maintenance_window is not None or self.profile_window is not None:
            return
        bridge = self._bridge_factory(self.config_path, parent=self,
                                      provider_override=self._maintenance_provider_override)
        self.maintenance_window = self._window_factory(bridge)
        if self._settings_geometry is not None:
            self.maintenance_window.restoreGeometry(self._settings_geometry)
        if self._return_settings_tab == 6 and hasattr(self.maintenance_window, 'tabs'):
            self.maintenance_window.tabs.setCurrentIndex(2)
        self.maintenance_window.finished.connect(self._maintenance_finished)
        self.maintenance_window.open()

    @Slot(str)
    def _maintenance_finished(self, action: str) -> None:
        # MaintenanceWindow emits this only after the worker thread has exited.
        previous = self.maintenance_window
        self.maintenance_window = None
        if previous is not None:
            if hasattr(previous, 'saveGeometry'):
                self._settings_geometry = previous.saveGeometry()
            previous.bridge.deleteLater()
            previous.deleteLater()
        if action == "start":
            self._start_host()
        elif action == "profiles":
            self._show_profiles()
        else:
            self._quit()

    def _show_profiles(self) -> None:
        if self.host is not None or self.maintenance_window is not None or self.profile_window is not None:
            return
        bridge = self._profile_bridge_factory(self.config_path, parent=self,
                    provider_override=self._maintenance_provider_override)
        self.profile_window = self._profile_window_factory(bridge)
        if self._settings_geometry is not None:
            self.profile_window.restoreGeometry(self._settings_geometry)
        self.profile_window.finished.connect(self._profiles_finished)
        if hasattr(self.profile_window, "initial_action"):
            self.profile_window.initial_action = self._profile_action
        self._profile_action = ""
        self.profile_window.open()
        if self._startup_failed:
            self._startup_failed = False
            self.profile_window.startup_notice = "后台打开失败，资源已关闭。可以重试打开工作室，或进入模型连接与维护。"
            if self._startup_reason:
                self.profile_window.startup_notice += "\n" + self._startup_reason
            self._startup_reason = ""
            if hasattr(self.profile_window, "status_message"):
                self.profile_window.status_message(self.profile_window.startup_notice)
            else:
                self.profile_window.status.setText(self.profile_window.startup_notice)

    @Slot(str)
    def _profiles_finished(self, action: str) -> None:
        # ProfileWindow waits for the same bounded maintenance worker to exit.
        previous = self.profile_window
        self.profile_window = None
        if previous is not None:
            if hasattr(previous, 'saveGeometry'):
                self._settings_geometry = previous.saveGeometry()
            previous.bridge.deleteLater()
            previous.deleteLater()
        if action == "start":
            self._start_host()
        elif action == "maintenance":
            self._show_maintenance()
        else:
            self._quit()

    def _quit(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.quit()
