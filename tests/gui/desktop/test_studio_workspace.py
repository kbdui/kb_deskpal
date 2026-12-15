"""Exercise the production plugin entry point without opening real folders."""

from pathlib import Path

from PySide6.QtCore import QSettings

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_window import QFileDialog, QDesktopServices, StudioWindow
from tests.support.studio import evaluate
from tests.support.window import FakeBridge


def test_workspace_plugin_controls_and_screenshot_link(qtbot, tmp_path, monkeypatch):
    bridge = FakeBridge()
    bridge.set_state("Ready")
    preferences = GuiPreferences(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    window = StudioWindow(bridge, preferences)
    qtbot.addWidget(window)
    window.show()
    active = tmp_path / "原目录"
    target = tmp_path / "新目录"
    active.mkdir()
    target.mkdir()
    opened = []

    def open_folder(url):
        opened.append(Path(url.toLocalFile()))
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", open_folder)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(target))

    def click(selector):
        qtbot.waitUntil(lambda: evaluate(qtbot, window, f"!!document.querySelector('{selector}')"))
        evaluate(qtbot, window, f"document.querySelector('{selector}').click()")

    try:
        qtbot.waitUntil(lambda: window.attached, timeout=15000)
        click('[data-page="plugins"]')
        click('[data-tab="pluginTab"][data-value="providers"]')
        qtbot.waitUntil(lambda: bool(bridge.requests_for("workspace_status")))
        bridge.answer(bridge.requests_for("plugins_catalog")[-1], {"items": [
            {"id": "workspace", "name": "工作区文件"}, {"id": "screen", "name": "屏幕截图"},
        ]})
        snapshot = {"active_path": str(active), "configured_path": str(active), "revision": "rev1",
                    "restart_required": False, "environment_override": False}
        bridge.answer(bridge.requests_for("workspace_status")[-1], snapshot)
        click('[data-provider="1"]')
        click('[data-action="plugin-workspace"]')
        click('[data-action="workspace-open"]')
        qtbot.waitUntil(lambda: opened == [active])
        click('[data-action="workspace-pick"]')
        qtbot.waitUntil(lambda: bool(bridge.requests_for("workspace_save")))
        request = bridge.requests_for("workspace_save")[-1]
        assert request["parameters"] == {"path": str(target), "expected_revision": "rev1"}
        bridge.answer(request, {**snapshot, "configured_path": str(target), "restart_required": True})
        qtbot.waitUntil(lambda: evaluate(qtbot, window,
            "document.querySelector('.ds-detail')?.textContent.includes('重启 Deskpal 后使用新目录')"))
        assert evaluate(qtbot, window, "document.querySelector('.ds-detail').textContent.includes('原目录')")
        assert evaluate(qtbot, window, "document.querySelector('.ds-detail').textContent.includes('新目录')")
    finally:
        window.release_studio()
