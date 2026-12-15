"""Main-window settings through the production WebChannel, with synthetic inputs."""

from PySide6.QtCore import QSettings

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_window import StudioWindow
from tests.support.studio import evaluate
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

    def click(selector):
        qtbot.waitUntil(lambda: evaluate(qtbot, window, f"!!document.querySelector('{selector}')"))
        evaluate(qtbot, window, f"document.querySelector('{selector}').click()")

    def answer(operation, snapshot):
        qtbot.waitUntil(lambda: bool(bridge.requests_for(operation)))
        bridge.answer(bridge.requests_for(operation)[-1], snapshot)

    try:
        qtbot.waitUntil(lambda: window.attached, timeout=15000)
        window.show_settings(4)
        answer("model_connection_settings", {"base_url": "https://model.example/v1", "model": "synthetic",
            "execution_location": "cloud", "credential_present": True, "requires_key": True, "revision": "r1"})
        qtbot.waitUntil(lambda: evaluate(qtbot, window, "!!document.querySelector('[data-form=inline-connection]')"))
        assert evaluate(qtbot, window, "document.querySelectorAll('[data-form=inline-connection] input').length===2")
        assert evaluate(qtbot, window, "!document.querySelector('[data-action=maintenance]') && document.querySelector('#ds-overlay').hidden")
        evaluate(qtbot, window, "document.querySelector('[name=base_url]').value='https://new.example/v1';true")
        click('[data-form="inline-connection"] [type="submit"]')
        qtbot.waitUntil(lambda: evaluate(qtbot, window, "document.querySelector('.ds-settings-feedback').textContent.includes('API 密钥')"))
        assert not operations
        evaluate(qtbot, window, """(() => {
            const form = document.querySelector('[data-form=inline-connection]');
            form.elements.base_url.value='https://new.example/v1';
            form.elements.secret.value='synthetic-key';
            return true;
        })()""")
        click('[data-form="inline-connection"] [type="submit"]')
        qtbot.waitUntil(lambda: len(operations) == 1)
        assert operations[0] == ("setup_save", {"values": {"base_url": "https://new.example/v1", "credential_mode": "system_vault"},
            "expected_revision": "r1", "credential_action": "replace"}, "synthetic-key")
        assert evaluate(qtbot, window, "document.querySelector('[name=secret]').value==='' ")
        window.settings_feedback("model", "保存完成")

        click('[data-setting="role"]')
        answer("role_profiles", {"selected_id": "a", "profiles": [{"id": "a", "name": "原角色"}, {"id": "b", "name": "新角色"}]})
        qtbot.waitUntil(lambda: evaluate(qtbot, window, "document.querySelector('#ds-active-role')?.value==='a'"))
        click('[data-action="role-manage"]')
        assert evaluate(qtbot, window, "!!document.querySelector('#ds-role-manage-target')")
        click('[data-action="close-modal"]')
        evaluate(qtbot, window, """(() => {
            const roles = document.querySelector('#ds-active-role');
            roles.value='b'; roles.dispatchEvent(new Event('change',{bubbles:true})); return true;
        })()""")
        qtbot.waitUntil(lambda: len(operations) == 2)
        assert operations[1] == ("profile_select", {"profile_id": "b", "previous_profile": "a"}, "")

        window.settings_feedback("role", "切换完成")
        click('[data-setting="data"]')
        assert evaluate(qtbot, window, "!document.querySelector('.ds-setting-content').textContent.includes('运行维护')")
        assert evaluate(qtbot, window, "!!document.querySelector('[data-action=backup]') && !!document.querySelector('[data-action=restore]')")
    finally:
        window.release_studio()
