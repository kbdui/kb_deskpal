"""Exercise the conversation menu and dialogs in the production WebEngine surface."""

import pytest
from PySide6.QtCore import QSettings

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_surface import StudioSurface
from deskpal.gui.studio_window import StudioWindow
from tests.support.studio import evaluate
from tests.support.window import FakeBridge


@pytest.mark.parametrize("mode", ["main", "pet"])
def test_conversation_groups_and_modal_cover_the_window(qtbot, mode):
    widget = StudioSurface()
    qtbot.addWidget(widget)
    daily = dict(id="daily", title="日常聊天", archived=False)
    project = dict(id="research", title="AI Research", archived=False)
    old = dict(id="old", title="已完成的项目", archived=True)
    chat = dict(id="research", default="daily", title=project["title"], sessions=[project, daily],
                available=True, modelReady=True, canSend=True, items=[])
    commands = []

    def attached():
        widget.port.publish("init", dict(mode=mode, lifecycle="Ready", prefs={}))
        widget.port.publish("chat", chat)

    def action(name, args):
        commands.append((name, args))
        if name == "archived-sessions":
            archived = not chat.get("archived", False)
            chat.update(archived=archived, sessions=[daily, old] if archived else [daily, project])
            widget.port.publish("chat", chat)

    def click(selector):
        qtbot.waitUntil(lambda: evaluate(qtbot, widget, f"!!document.querySelector('{selector}')"))
        evaluate(qtbot, widget, f"document.querySelector('{selector}').click();true")

    widget.port.attached.connect(attached)
    widget.port.action.connect(action)
    width, height = (950, 700) if mode == "main" else (360, 400)
    widget.resize(width, height)
    widget.show()
    widget.load_studio()

    try:
        qtbot.waitUntil(lambda: evaluate(qtbot, widget, "document.querySelector('.ds-session-label')?.textContent==='AI Research'"), timeout=15000)
        click('[data-action="session-menu"]')
        assert evaluate(qtbot, widget, """(() => {
            const menu = document.querySelector('#ds-session-menu');
            const rows = menu.querySelectorAll('[data-session]');
            return rows[0].dataset.session === 'daily' && rows[1].getAttribute('aria-current') === 'true'
                && !!menu.querySelector('.ds-session-menu-header [data-action=new-session]')
                && !!menu.querySelector('.ds-session-menu-footer [data-action=archived-sessions]')
                && !menu.querySelector('[data-action=manage-session]');
        })()""")
        click('[data-action="archived-sessions"]')
        qtbot.waitUntil(lambda: evaluate(qtbot, widget, "!!document.querySelector('#ds-session-menu [data-session=old]')"))
        assert evaluate(qtbot, widget, "!document.querySelector('#ds-session-menu [data-session=daily]')")
        assert evaluate(qtbot, widget, "document.querySelector('.ds-session-button').textContent==='AI Research'")
        click('[data-action="archived-sessions"]')
        click('[data-action="new-session"]')
        assert evaluate(qtbot, widget, """(() => {
            const root = document.querySelector('#deskpal-studio');
            const overlay = document.querySelector('#ds-overlay');
            const panel = overlay.querySelector('.ds-session-dialog').getBoundingClientRect();
            const a = root.getBoundingClientRect(), b = overlay.getBoundingClientRect();
            return document.querySelector('#ds-session-menu').hidden && root.querySelector('.ds-layout').inert
                && document.activeElement.name === 'title' && Math.abs(a.top - b.top) < 1
                && Math.abs(a.bottom - b.bottom) < 1 && Math.abs(a.left - b.left) < 1 && Math.abs(a.right - b.right) < 1
                && panel.width < b.width && panel.height < b.height;
        })()""")
        click('[data-action="close-modal"]')
        click('[data-action="manage-session"]')
        assert evaluate(qtbot, widget, "document.querySelector('[data-form=rename] [type=submit]').disabled")
        assert evaluate(qtbot, widget, "document.querySelectorAll('.ds-session-management-row').length===2")
        click('[data-action="delete-session"]')
        assert evaluate(qtbot, widget, "document.querySelector('.ds-session-delete-prompt strong').textContent==='AI Research'")
        assert not any(name == "delete-session" for name, _ in commands)
        click('[data-action="back-to-session-management"]')
        evaluate(qtbot, widget, """(() => {
            const input = document.querySelector('[data-form=rename] [name=title]');
            input.value = '新研究名称'; input.dispatchEvent(new Event('input',{bubbles:true}));
        })()""")
        assert evaluate(qtbot, widget, "!document.querySelector('[data-form=rename] [type=submit]').disabled")
        click('[data-form="rename"] [type="submit"]')
        qtbot.waitUntil(lambda: ("rename", {"id": "research", "title": "新研究名称"}) in commands)
        click('[data-action="manage-session"]')
        click('[data-action="delete-session"]')
        click('[data-action="confirm-delete"]')
        qtbot.waitUntil(lambda: ("delete-session", {"id": "research"}) in commands)
    finally:
        widget.release_studio()


def test_rich_reply_renders_tables_math_and_routed_file_actions(qtbot):
    widget = StudioSurface()
    qtbot.addWidget(widget)
    actions = []
    reply = dict(id="reply", kind="assistant_message", task_id="task", body=(
        "## 研究结果\n\n| 指标 | 数值 |\n| --- | --- |\n| 召回率 | 1 |\n\n"
        r"$x^2$，\(\frac{1}{2}\)。" "\n\n"
        r"$$\frac{2}{3}$$" "\n\nhttps://example.org/paper\n\n"
        "[不允许的链接](javascript:alert(1)) <img src=x onerror=alert(1)>\n\n```python\nprint(1)\n```"),
        attachments=[dict(id="attachment", path="research/weekly.md", name="weekly.md", openable=True)])

    def attached():
        widget.port.publish("init", dict(mode="main", lifecycle="Ready", prefs={}))
        widget.port.publish("chat", dict(id="daily", default="daily", modelReady=True, items=[reply]))

    widget.port.attached.connect(attached)
    widget.port.action.connect(lambda name, args: actions.append((name, args)))
    widget.resize(900, 690)
    widget.show()
    widget.load_studio()
    try:
        qtbot.waitUntil(lambda: evaluate(qtbot, widget, "!!document.querySelector('.chat-table table')"), timeout=15000)
        assert evaluate(qtbot, widget, "document.querySelectorAll('.chat-rich mfrac').length===2")
        assert evaluate(qtbot, widget, "document.querySelector('.chat-rich mfrac').getBoundingClientRect().height > 0")
        assert evaluate(qtbot, widget, "!document.querySelector('.chat-rich img') && document.querySelectorAll('.chat-rich a').length===1")
        for selector in (".chat-rich a", "[data-chat-copy-code]", "[data-action=attachment-open]", "[data-action=attachment-reveal]"):
            evaluate(qtbot, widget, f"document.querySelector('{selector}').click();true")
        qtbot.waitUntil(lambda: ('attachment-reveal', {'item_id': 'reply', 'attachment_id': 'attachment'}) in actions)
        assert ('attachment-open', {'item_id': 'reply', 'attachment_id': 'attachment'}) in actions
        assert ('open-web-link', {'url': 'https://example.org/paper'}) in actions
        assert ('copy-chat-code', {'text': 'print(1)'}) in actions
    finally:
        widget.release_studio()


def test_uncertain_review_saves_without_a_note_and_updates_the_card(qtbot, tmp_path):
    bridge = FakeBridge()
    bridge.set_state("Ready")
    preferences = GuiPreferences(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))
    window = StudioWindow(bridge, preferences)
    qtbot.addWidget(window)
    window.show()
    coordinator = window.chat_coordinator
    coordinator.timer.stop()
    review = dict(task_id="task", task_revision=4, title="测试核实", status="Uncertain",
                  available_actions=["review_uncertain"])
    try:
        qtbot.waitUntil(lambda: window.attached, timeout=15000)
        window.identity = "daily"
        coordinator.timelines["daily"] = [dict(id="task:task_card", task_id="task", kind="task_card", visible=True)]
        coordinator.set_review("task", review)
        assert evaluate(qtbot, window, "document.querySelector('.ds-task').textContent.includes('结果待核实')")
        evaluate(qtbot, window, "document.querySelector('[data-task-action=review_uncertain]').click();true")
        assert evaluate(qtbot, window, "!document.querySelector('[data-form=task-input] [name=text]').required")
        evaluate(qtbot, window, """(() => {
            const reviewForm=document.querySelector('[data-form=task-input]');
            reviewForm.elements.verdict.value='not_occurred';reviewForm.requestSubmit();return true;
        })()""")
        qtbot.waitUntil(lambda: bool(bridge.requests_for("review_uncertain")))
        request = bridge.requests_for("review_uncertain")[0]
        assert request["parameters"]["evidence"] == ""
        bridge.answer(request, dict(accepted=True, task_id="task", status="Uncertain", revision=5))
        qtbot.waitUntil(lambda: bool(bridge.requests_for("task_review")))
        bridge.answer(bridge.requests_for("task_review")[-1], {**review, "task_revision": 5, "review_verdict": "not_occurred"})
        qtbot.waitUntil(lambda: evaluate(qtbot, window, "document.querySelector('.ds-task').textContent.includes('已核实 · 未发生')"))
        assert evaluate(qtbot, window, "document.querySelector('#ds-toast').textContent.includes('已记录核实结果')")
        coordinator.set_review("task", {**review, "task_revision": 6, "review_verdict": "unknown"})
        assert evaluate(qtbot, window, "document.querySelector('.ds-task').textContent.includes('结果待核实')")
    finally:
        window.release_studio()
