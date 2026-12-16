"""Main-window settings through the production Qt Quick controls, with synthetic inputs."""

from PySide6.QtCore import QSettings

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_window import StudioWindow
from tests.support.studio import click, named, visible_text
from tests.support.window import FakeBridge


def test_inline_settings_only_send_needed_fields_and_keep_role_operations_on_the_page(qtbot, tmp_path):
    bridge = FakeBridge()
    bridge.set_state("Ready")
    preferences = GuiPreferences(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    window = StudioWindow(bridge, preferences)
    qtbot.addWidget(window)
    window.show()
    operations = []
    window.settings_requested.connect(lambda *args: operations.append(args))

    def answer(operation, snapshot):
        qtbot.waitUntil(lambda: bool(bridge.requests_for(operation)))
        bridge.answer(bridge.requests_for(operation)[-1], snapshot)

    try:
        qtbot.waitUntil(lambda: window.attached, timeout=15000)
        window.show_settings(4)
        answer("model_connection_settings", {"model": "deepseek-flash", "configured": True, "revision": "r1"})
        qtbot.waitUntil(lambda: named(window, "modelStatus").property("text") == "已配置")
        assert "DeepSeek" in visible_text(window) and "deepseek-flash" in visible_text(window)
        assert "连接地址" not in visible_text(window) and "模型名称" not in visible_text(window)
        click(qtbot, window, "测试连接")
        named(window, "confirmation").accept()
        answer("model_connection_test", {"verified": True})
        qtbot.waitUntil(lambda: "连接正常" in named(window, "toast").property("text"))
        assert not operations
        named(window, "modelSecret").setProperty("text", "synthetic-key")
        click(qtbot, window, "保存并应用")
        qtbot.waitUntil(lambda: len(operations) == 1)
        assert operations[0] == ("setup_save", {"values": {
            "provider": "deepseek", "model": "deepseek-flash", "base_url": "https://api.deepseek.com",
            "protocol": "responses", "execution_location": "cloud", "api_key_env": "DEEPSEEK_API_KEY",
            "credential_mode": "system_vault"}, "expected_revision": "r1", "credential_action": "replace"}, "synthetic-key")
        assert named(window,"modelSecret").property("text")==""
        window.settings_feedback("model","保存完成")
        window.show_settings(0)
        answer("role_profiles", {"selected_id": "a", "profiles": [{"id": "a", "name": "原角色"}, {"id": "b", "name": "新角色"}]})
        qtbot.waitUntil(lambda: named(window,"activeRole").property("currentIndex")==0)
        click(qtbot,window,"管理")
        assert named(window,"manageRole").property("visible")
        named(window,"manageRole").close()
        named(window,"activeRole").activated.emit(1)
        qtbot.waitUntil(lambda: len(operations) == 2)
        assert operations[1] == ("profile_select", {"profile_id": "b", "previous_profile": "a"}, "")

        window.settings_feedback("role", "切换完成")
        window.show_settings(3)
        assert "运行维护" not in visible_text(window)
        assert "导出备份" in visible_text(window) and "选择备份" in visible_text(window)
    finally:
        window.release_studio()


def test_setup_only_sends_deepseek_credentials_through_sensitive_channel(qtbot):
    from PySide6.QtCore import Signal
    from deskpal.gui.studio_service import StudioMaintenanceWindow

    class SetupBridge(FakeBridge):
        stopped = Signal()

        def send_sensitive(self, operation, parameters, *, credential_secret, generation):
            assert credential_secret == "fake-new-key"
            return self.send(operation, parameters, generation=generation)

    bridge = SetupBridge()
    window = StudioMaintenanceWindow(bridge)
    qtbot.addWidget(window)
    window.open()
    try:
        qtbot.waitUntil(lambda: bool(bridge.requests_for("setup_status")))
        bridge.answer(bridge.sent[-1], {"revision": "missing", "config_exists": False,
            "connection": {"revision": "missing", "model": "deepseek-flash"},
            "values": {"provider": "openai", "base_url": "https://old.invalid",
                       "data_dir": "data", "model_cache_dir": "data/models/fastembed"}})
        qtbot.waitUntil(lambda: "deepseek-flash" in visible_text(window))
        assert "服务地址" not in visible_text(window) and "模型位置" not in visible_text(window)
        named(window, "modelSecret").setProperty("text", "fake-new-key")
        click(qtbot, window, "保存配置")
        qtbot.waitUntil(lambda: bool(bridge.requests_for("setup_save")))
        parameters = bridge.sent[-1]["parameters"]
        assert parameters["credential_action"] == "replace"
        assert parameters["values"]["base_url"] == "https://api.deepseek.com"
        assert parameters["values"]["provider"] == "deepseek"
        assert "fake-new-key" not in repr(parameters)
        assert not named(window, "modelSecret").property("text")
    finally:
        window.release_studio()
