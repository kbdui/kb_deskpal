"""离屏验证自主目标页的选择、版本和结束确认。"""

from deskpal.gui.studio_surface import StudioSurface
from tests.support.studio import click, named, visible_text


def test_goal_actions(qtbot):
    widget = StudioSurface()
    qtbot.addWidget(widget)
    events = []
    widget.port.action.connect(lambda key, args: events.append((key, args)))
    widget.resize(1080, 740)
    widget.load_studio()
    widget.show()
    try:
        widget.port.publish("init", dict(mode="main", lifecycle="Ready", prefs={}))
        widget.port.publish("route", dict(page="activity"))
        click(qtbot, widget, "自主目标")
        qtbot.waitUntil(lambda: any(k == "load" and v.get("tab") == "pursuits" for k, v in events))
        request = next(v["request"] for k, v in reversed(events) if k == "load" and v.get("tab") == "pursuits")
        row = dict(
            id="story",
            category="pursuit",
            revision=3,
            title="写作",
            status="active",
            motivation="试试对话叙事",
            success_criteria="写一篇小故事",
            runs=1,
        )
        widget.port.publish(
            "data", dict(key="activity", request=request, value=dict(items=[row], has_more=False))
        )
        qtbot.waitUntil(lambda: "试试对话叙事" in visible_text(widget))
        click(qtbot, widget, "暂停目标")
        assert ("pursuit-pause", dict(id="story", revision=3)) in events
        click(qtbot, widget, "结束目标")
        assert not any(k == "pursuit-end" for k, v in events)
        named(widget, "confirmation").accept()
        qtbot.waitUntil(lambda: ("pursuit-end", dict(id="story", revision=3)) in events)
    finally:
        widget.release_studio()
