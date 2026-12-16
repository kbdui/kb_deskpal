"""Desktop controls are real Qt Quick items. JavaScript is only used on web previews and mobile."""
from types import SimpleNamespace

from PySide6.QtCore import QObject


def elements(window):
    stack = [window.view.quickWindow().contentItem()]
    while stack:
        item = stack.pop()
        if item.isVisible():
            yield item
            stack.extend(item.childItems())


def named(window, key):
    item = window.view.rootObject().findChild(QObject, key)
    if item is None:
        item = next((obj for obj in elements(window) if obj.objectName() == key), None)
    assert item is not None, key
    return item


def visible_text(window):
    return "\n".join(str(obj.property("text") or "") for obj in elements(window))


def click(qtbot, window, title):
    def button():
        return next((item for item in elements(window) if item.property("text") == title
                     and hasattr(item, "click") and item.isEnabled()), None)
    qtbot.waitUntil(lambda: button() is not None, timeout=2500)
    button().click()


def populate(window, **chat):
    values = dict(default="daily", prepend=False, locate="", reviews={}, events={}, submissions=[], items=[])
    window.port.chat({**values, **chat}, SimpleNamespace(text="", revision=0))


def edit_draft(qtbot, window, value):
    qtbot.waitUntil(lambda: window.attached and bool(window.identity))
    named(window, "composer").setProperty("text", value)
    qtbot.waitUntil(lambda: window.chat_coordinator.draft(window.identity).text == value)


def evaluate(qtbot, window, script):
    results = []
    window.page.runJavaScript(script, results.append)
    qtbot.waitUntil(lambda: bool(results), timeout=5000)
    return results[0]
