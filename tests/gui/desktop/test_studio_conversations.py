"""桌面 QML 聊天、选词、任务与两窗口之间的真实信号。"""

import pytest
from PySide6.QtCore import QSettings, Qt

from deskpal.gui.preferences import GuiPreferences
from deskpal.gui.studio_surface import StudioSurface
from deskpal.gui.studio_window import StudioWindow
from tests.support.studio import click, named, populate, visible_text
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
        populate(widget, **chat)

    def action(name, args):
        commands.append((name, args))
        if name == "archived-sessions":
            archived = not chat.get("archived", False)
            chat.update(archived=archived, sessions=[daily, old] if archived else [daily, project])
            populate(widget, **chat)

    def open_menu():
        button = named(widget, "sessionMenu")
        point = button.mapToScene(button.boundingRect().center()).toPoint()
        qtbot.mouseClick(widget.view, Qt.RightButton, pos=point)
        qtbot.waitUntil(lambda: named(widget,"sessionContext").property("visible"), timeout=1200)

    widget.port.attached.connect(attached)
    widget.port.action.connect(action)
    widget.resize(950 if mode=="main" else 410,650)
    widget.load_studio()
    widget.show()
    try:
        named(widget,"sessionMenu").click()
        qtbot.waitUntil(lambda: "AI Research" in visible_text(widget) and "日常聊天" in visible_text(widget))
        click(qtbot,widget,"查看已归档会话")
        qtbot.waitUntil(lambda: "已完成的项目" in visible_text(widget))
        assert "日常聊天" not in visible_text(widget)
        click(qtbot,widget,"返回会话列表")
        click(qtbot,widget,"+ 新建")
        dialog=named(widget,"sessionDialog")
        assert dialog.property("modal") and dialog.property("width")<widget.width()
        assert named(widget,"sessionName").property("text")==""
        dialog.close()
        qtbot.waitUntil(lambda: not dialog.property("visible") and not named(widget,"confirmation").property("visible"))
        open_menu()
        click(qtbot,widget,"删除")
        assert not any(name=="delete-session" for name,_ in commands)
        named(widget,"confirmation").reject()
        qtbot.waitUntil(lambda: not named(widget,"confirmation").property("visible"))
        open_menu()
        click(qtbot, widget, "重命名")
        named(widget,"sessionName").setProperty("text","新研究名称")
        click(qtbot,widget,"保存名称")
        assert ("rename", {"id":"research","title":"新研究名称"}) in commands
        qtbot.waitUntil(lambda: not dialog.property("visible") and not named(widget,"confirmation").property("visible"))
        open_menu()
        click(qtbot,widget,"删除")
        named(widget,"confirmation").accept()
        assert ("delete-session", {"id":"research"}) in commands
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
        populate(widget, id="daily", modelReady=True, items=[reply])

    widget.port.attached.connect(attached)
    widget.port.action.connect(lambda name, args: actions.append((name, args)))
    widget.resize(900, 690)
    widget.show()
    widget.load_studio()
    try:
        html=widget.port.formatted(reply["body"])
        assert "<table" in html and "<img " not in html
        click(qtbot,widget,"查看完整排版")
        assert any(n=="formatted-message" and args["id"]=="reply" for n,args in actions)
        for label,op in [("打开","attachment-open"),("定位","attachment-reveal")]:
            click(qtbot,widget,label)
            assert (op, {"item_id":"reply","attachment_id":"attachment"}) in actions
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
        qtbot.waitUntil(lambda: "结果待核实" in visible_text(window))
        click(qtbot, window, "核实结果")
        named(window,"verdict").setProperty("currentIndex",2)
        assert not named(window,"reviewNote").property("text")
        click(qtbot, window, "提交")
        qtbot.waitUntil(lambda: bool(bridge.requests_for("review_uncertain")))
        request = bridge.requests_for("review_uncertain")[0]
        assert request["parameters"]["evidence"] == ""
        bridge.answer(request, dict(accepted=True, task_id="task", status="Uncertain", revision=5))
        qtbot.waitUntil(lambda: bool(bridge.requests_for("task_review")))
        bridge.answer(bridge.requests_for("task_review")[-1], {**review, "task_revision": 5, "review_verdict": "not_occurred"})
        qtbot.waitUntil(lambda: "已核实 · 未发生" in visible_text(window))
        assert "已记录核实结果" in named(window,"toast").property("text")
        coordinator.set_review("task", {**review, "task_revision": 6, "review_verdict": "unknown"})
        qtbot.waitUntil(lambda:"结果待核实" in visible_text(window))
    finally:
        window.release_studio()


def test_fast_composition_and_late_receipts(qtbot, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QInputMethodEvent
    from PySide6.QtWidgets import QApplication
    from deskpal.gui.studio_window import StudioPetChat

    bridge = FakeBridge()
    bridge.set_state("Ready")
    main = StudioWindow(bridge, GuiPreferences(QSettings(str(tmp_path/"prefs.ini"), QSettings.IniFormat)))
    coordinator = main.chat_coordinator
    coordinator.timer.stop()
    coordinator.conversations = {k:dict(id=k,title=k,context_epoch=1) for k in ("daily","other")}
    coordinator.default_id = "daily"
    coordinator.model_ready = True
    coordinator.conversations_changed.emit()
    pet = StudioPetChat(coordinator)
    qtbot.addWidget(main)
    qtbot.addWidget(pet)
    try:
        main.show()
        main.activateWindow()
        main.view.setFocus()
        field = named(main, "composer")
        field.forceActiveFocus()
        qtbot.waitUntil(lambda: field.property("activeFocus"))
        qtbot.keyClicks(main.view, "abcdef")
        field.setProperty("cursorPosition", 3)
        QApplication.sendEvent(main.view, QInputMethodEvent("nihao", []))
        for i in range(3):
            rows = [dict(id=str(k), sequence=k, kind="assistant_message", body="**测试**") for k in range(50+i)]
            coordinator._timeline("daily", {"items":rows}, False)
        assert named(main,"composer") is field and field.property("inputMethodComposing")
        assert field.property("cursorPosition")==3
        commit = QInputMethodEvent()
        commit.setCommitString("你好")
        QApplication.sendEvent(main.view, commit)
        qtbot.waitUntil(lambda: named(pet,"composer").property("text")=="abc你好def")
        main.port.publish("draft",dict(id="daily",revision=0,text="延迟快照"))
        assert field.property("text")=="abc你好def"
        qtbot.keyClicks(main.view, "z")
        main._select("other")
        assert field.property("text")==""
        main._select("daily")
        assert field.property("text")=="abc你好zdef"
        qtbot.keyClick(main.view,Qt.Key_Return)
        assert field.property("text")==""
        qtbot.keyClicks(main.view,"next")
        coordinator._submitted(next(iter(coordinator.submissions)),{"accepted":True})
        qtbot.waitUntil(lambda:named(pet,"composer").property("text")=="next")
        qtbot.keyClick(main.view,Qt.Key_Return)
        qtbot.keyClicks(main.view,"again")
        command = next(iter(coordinator.submissions))
        coordinator._submitted(command,{"accepted":False})
        assert field.property("text")=="again"
        coordinator.recover_submission(command)
        assert field.property("text")=="next\nagain"
        coordinator.conversations["daily"]["awaiting_input"] = [dict(task_id="t",revision=3,question="时间？")]
        coordinator.conversations_changed.emit()
        coordinator.conversations["daily"]["awaiting_input"] = []
        coordinator.conversations_changed.emit()
        assert named(main,"composePanel").property("stale")
        qtbot.keyClick(main.view,Qt.Key_Return)
        assert not coordinator.submissions
    finally:
        pet._disposing=True
        main._allow_close=True
        pet.close()
        main.close()


def test_slow_scroll_releases_bottom_even_when_next_row_arrives(qtbot):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    window = StudioSurface()
    qtbot.addWidget(window)
    rows = [dict(id=str(i), kind="user_message", body="研究记录 "*16) for i in range(28)]

    def show_chat():
        window.port.publish("init", dict(mode="main", lifecycle="Ready", prefs={}))
        populate(window, id="research", items=rows)

    window.port.attached.connect(show_chat)
    window.resize(860, 640)
    window.show()
    window.load_studio()
    try:
        thread = named(window, "timeline")
        qtbot.waitUntil(lambda: thread.property("contentHeight") > 1200 and thread.property("atYEnd") is True)
        point = thread.mapToScene(thread.boundingRect().center())
        event = QWheelEvent(point, window.view.mapToGlobal(point.toPoint()), QPoint(0, 12),
                            QPoint(0, 12), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        QApplication.sendEvent(window.view, event)
        qtbot.waitUntil(lambda: not thread.property("atYEnd") and not thread.property("moving"))
        assert not thread.property("follow")
        rows.append(dict(id="new", kind="user_message", body="更新"))
        populate(window, id="research", items=rows)
        qtbot.wait(120)
        assert not thread.property("atYEnd") and not thread.property("follow")
    finally:
        window.release_studio()


def test_dropped_file_can_be_sent_alone_and_recovered(qtbot, tmp_path):
    from PySide6.QtCore import QUrl

    bridge = FakeBridge()
    bridge.set_state("Ready")
    window = StudioWindow(bridge, GuiPreferences(QSettings(str(tmp_path/"prefs.ini"), QSettings.IniFormat)))
    qtbot.addWidget(window)
    c = window.chat_coordinator
    c.timer.stop()
    c.conversations = {"daily":dict(id="daily", title="日常", context_epoch=1)}
    c.default_id = "daily"
    c.model_ready = True
    c.conversations_changed.emit()
    window.show()
    try:
        qtbot.waitUntil(lambda: window.attached and window.identity == "daily")
        file = tmp_path / "notes.md"
        file.write_bytes(b"first")
        window._action("upload-drop", {"urls":[QUrl.fromLocalFile(str(file)).toString()]})
        qtbot.waitUntil(lambda: "notes.md" in visible_text(window))
        click(qtbot, window, "notes.md")
        preview = named(window, "uploadPreview")
        qtbot.waitUntil(lambda: preview.property("visible") and "first" in visible_text(window))
        preview.close()
        qtbot.waitUntil(lambda: not preview.property("visible"))
        file.write_bytes(b"edited")
        click(qtbot, window, "发送")
        command = next(iter(c.submissions))
        assert c.submissions[command]["parameters"]["uploads"][0].content == b"first"
        assert not c.uploads.files
        c._submitted(command, {"accepted":False})
        assert c.uploads.files["daily"][0].content == b"first"
        assert not c.draft("daily").text
        c.timelines["daily"] = [dict(id="u", kind="user_message", body="look",
                                     uploads=[dict(id="f", name="notes.md", size=5)])]
        c.timeline_changed.emit("daily")
        click(qtbot, window, "再用")
        ticket = next(iter(window._upload_reads))
        bridge.image_reply.emit(dict(request_id=ticket, upload=c.uploads.files["daily"][0]))
        assert len(c.uploads.files["daily"]) == 2
    finally:
        window._allow_close = True
        window.close()
