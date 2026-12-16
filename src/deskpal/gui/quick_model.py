"""桌面窗口独立的视图模型。消息、草稿、页面结果走不同的更新路径。"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, Property, Qt, Signal, Slot
from PySide6.QtGui import QFontDatabase, QTextDocument, QTextDocumentFragment

from deskpal.response.failures import failure_reason
from .display_text import friendly_time


class MessageModel(QAbstractListModel):
    Row = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.rows: list[dict] = []

    def roleNames(self):
        return {self.Row: b"entry"}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role == self.Row and 0 <= index.row() < len(self.rows):
            return self.rows[index.row()]
        return None

    def update_rows(self, rows: list[dict], reset: bool = False) -> None:
        """仅会话切换重置模型。历史翻页、回执及任务卡按稳定 id 增删改。"""
        if reset:
            self.beginResetModel()
            self.rows = rows
            self.endResetModel()
            return
        needed = {r["id"] for r in rows}
        for i in range(len(self.rows) - 1, -1, -1):
            if self.rows[i]["id"] not in needed:
                self.beginRemoveRows(QModelIndex(), i, i)
                self.rows.pop(i)
                self.endRemoveRows()
        i = 0
        while i < len(rows):
            row = rows[i]
            if i == len(self.rows) or row["id"] != self.rows[i]["id"]:
                # 绝大多数情况为头部翻页或尾部追加，合并成一次通知。
                existing = {r["id"]: j for j, r in enumerate(self.rows[i:], i)}
                if row["id"] in existing:
                    src = existing[row["id"]]
                    self.beginMoveRows(QModelIndex(), src, src, QModelIndex(), i)
                    self.rows.insert(i, self.rows.pop(src))
                    self.endMoveRows()
                else:
                    end = i + 1
                    while end < len(rows) and rows[end]["id"] not in existing:
                        end += 1
                    self.beginInsertRows(QModelIndex(), i, end - 1)
                    self.rows[i:i] = rows[i:end]
                    self.endInsertRows()
                    i = end
                    continue
            if self.rows[i] != row:
                self.rows[i] = row
                self.dataChanged.emit(self.index(i), self.index(i), [self.Row])
            i += 1


class DesktopModel(QObject):
    action = Signal(str, dict)
    attached = Signal()
    update = Signal(str, "QVariant")
    flush = Signal()
    focusInput = Signal()
    scroll = Signal(bool, int)

    def __init__(self, parent):
        super().__init__(parent)
        self._messages = MessageModel(self)
        self._chat = {}
        self._identity = ""
        self._revision = -1

    @Property(QObject, constant=True)
    def messages(self):
        return self._messages

    @Property(str, constant=True)
    def icons(self):
        return "Segoe Fluent Icons" if "Segoe Fluent Icons" in QFontDatabase.families() else "Segoe MDL2 Assets"

    @Slot(str, "QVariantMap")
    def send(self, name: str, args: dict):
        # QML 的 parseInt 和运算结果通过 QVariantMap 可能变为浮点数。
        # 仅将协议中明确声明的整数字段还原，后端继续验证范围及类型。
        if name == "mobile" and args.get("operation") == "mobile_enable":
            config = args.get("parameters")
            if isinstance(config, dict):
                port = config.get("port")
                if isinstance(port, float) and port.is_integer():
                    config["port"] = int(port)
        self.action.emit(name, args)

    @Slot(str, result=str)
    def date(self, value):
        return friendly_time(value) if value else ""

    @Slot("QVariant", result=str)
    def details(self, value):
        if hasattr(value, 'toVariant'):
            value = value.toVariant()
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)

    @Slot(str, bool, result=str)
    def formatted(self, value, dark=False):
        # 只允许 Qt 解析 Markdown，禁止消息内 HTML 和图片触发外部资源读取。
        doc = QTextDocument()
        doc.setMarkdown(value, QTextDocument.MarkdownFeature.MarkdownDialectGitHub |
                        QTextDocument.MarkdownFeature.MarkdownNoHTML)
        html = QTextDocumentFragment(doc).toHtml()
        if dark:
            html = html.replace('color:#0000ff;', 'color:#afaaff;')
        return re.sub(r'<img\b[^>]*>', '', html, flags=re.I)

    def publish(self, kind: str, payload: Any):
        if kind == "clear":
            self._identity = ""
            self._revision = -1
            self._chat = {}
            self._messages.update_rows([], True)
        if kind == "draft":
            if payload["id"] != self._identity or payload["revision"] < self._revision:
                return
            self._revision = payload["revision"]
        self.update.emit(kind, payload)

    def chat(self, payload, draft):
        changed = payload["id"] != self._identity
        locate = payload.pop("locate")
        prepend = payload.pop("prepend")
        items = payload.pop("items")
        submissions = payload.pop("submissions")
        events = payload.pop("events")
        reviews = payload.pop("reviews")
        rows = []
        target = -1
        for item in items:
            if item.get("visible") is False:
                continue
            task = item.get("task_id")
            if item.get("redacted") or item.get("redacted_at") or item.get("scrubbed"):
                item = dict(id=item["id"], kind="system_notice", body="这条记录已清理。")
            elif item.get("kind") == "task_card":
                item = {**item, "info": reviews.get(task, {})}
            elif not item.get("body"):
                continue
            elif events.get(task):
                item = {**item, "events": events[task]}
            if locate and task == locate and (target < 0 or item.get("kind") == "task_card"):
                target = len(rows)
            rows.append(item)
        for row in submissions:
            rows.append(dict(row, id="pending:" + row["command_id"], body=row["request"], kind="user"))
        prior = self._messages.rows
        new_tail = bool(rows and (not prior or rows[-1]["id"] != prior[-1]["id"]))
        if changed or rows != prior:
            self._messages.update_rows(deepcopy(rows), changed)
        # 不将历史工具数据、消息正文或草稿放入常规页头更新。
        payload["records"] = {key: value["records"] for key, value in reviews.items() if "records" in value}
        payload["recordStates"] = {key: value["review"].get("status", "") for key, value in reviews.items()
                                   if "records" in value}
        payload["recordFailures"] = {}
        for key in payload["recordStates"]:
            task = reviews[key]["review"].get("task") or {}
            if payload["recordStates"][key] == "Failed" and isinstance(task.get("result"), dict):
                payload["recordFailures"][key] = failure_reason(task["result"], task.get("error"))
        if changed or self._chat != payload:
            self._chat = deepcopy(payload)
            self._identity = payload["id"]
            self.update.emit("chat", payload)
        if changed and draft is not None:
            self._revision = -1
            self.publish("draft", {"id": self._identity, "text": draft.text, "revision": draft.revision})
        if changed or locate or (new_tail and not prepend):
            self.scroll.emit(changed, target)
