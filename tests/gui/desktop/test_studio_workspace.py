"""Exercise the production plugin entry point without opening real folders."""

from pathlib import Path

from PySide6.QtCore import QSettings

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_window import QFileDialog, QDesktopServices, StudioWindow
from tests.support.studio import click, visible_text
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

    try:
        qtbot.waitUntil(lambda: window.attached, timeout=15000)
        window.set_page(3)
        click(qtbot,window,"插件")
        qtbot.waitUntil(lambda: bool(bridge.requests_for("workspace_status")))
        bridge.answer(bridge.requests_for("plugins_catalog")[-1], {"items": [
            {"id": "workspace", "name": "工作区文件"}, {"id": "screen", "name": "屏幕截图"},
        ]})
        snapshot = {"active_path": str(active), "configured_path": str(active), "revision": "rev1",
                    "restart_required": False, "environment_override": False}
        bridge.answer(bridge.requests_for("workspace_status")[-1], snapshot)
        click(qtbot,window,"屏幕截图")
        click(qtbot,window,"打开文件夹")
        qtbot.waitUntil(lambda: opened==[active])
        click(qtbot,window,"更改目录")
        qtbot.waitUntil(lambda: bool(bridge.requests_for("workspace_save")))
        request = bridge.requests_for("workspace_save")[-1]
        assert request["parameters"] == {"path": str(target), "expected_revision": "rev1"}
        bridge.answer(request, {**snapshot, "configured_path": str(target), "restart_required": True})
        qtbot.waitUntil(lambda:"重启后使用新目录" in visible_text(window))
        assert "原目录" in visible_text(window) and "新目录" in visible_text(window)
    finally:
        window.release_studio()
