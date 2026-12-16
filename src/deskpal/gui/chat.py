"""Persistent conversation state shared by independent window selections."""
from collections.abc import Callable
from pathlib import Path
from typing import Any
from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QHideEvent, QPainter, QPen, QPixmap, QShowEvent
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget)
from .components import (ChoiceBox as QComboBox, PushButton as QPushButton)
from .widgets import notice_label, ArrowComboBox, MessageInput, scroll, text_label
from .task_card import TaskCard
from deskpal.response.templates import legacy_chat_reply

from .conversation import ChatCoordinator, Draft, MAX_REVIEWS, MAX_DRAFTS, MAX_DRAFT_BYTES


class ScrollToBottomButton(QPushButton):
    """Translucent circular overlay with a crisp, theme-independent arrow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setStyleSheet("background:transparent; border:none; padding:0;")

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = self.rect().adjusted(2, 2, -2, -2)
        painter.setPen(QPen(QColor(224, 226, 230, 230), 1.5))
        painter.setBrush(QColor(255, 255, 255, 224))
        painter.drawEllipse(bounds)
        center_x = self.width() / 2
        center_y = self.height() / 2
        scale = min(self.width(), self.height())
        painter.setPen(QPen(QColor(25, 27, 30), max(1.6, scale / 24), Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(round(center_x), round(center_y - scale * .20), round(center_x), round(center_y + scale * .17))
        painter.drawLine(round(center_x - scale * .15), round(center_y + scale * .04), round(center_x), round(center_y + scale * .19))
        painter.drawLine(round(center_x + scale * .15), round(center_y + scale * .04), round(center_x), round(center_y + scale * .19))


class ChatView(QWidget):
    expand_requested = Signal(str, str)
    conversation_selected = Signal(str)
    directory_requested = Signal()
    execution_requested = Signal()
    _avatar_pixmaps: dict[str, QPixmap] = {}
    def __init__(self, coordinator: ChatCoordinator, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.coordinator, self.compact = coordinator, compact
        self.conversation_id = ""; self.task_id = ""; self._populating = False; self._draft_rejected = False
        self._signature: Any = None
        self._history_items: list[dict[str, Any]] | None = None; self._history_cursor: Any = None; self._history_more = False
        self._page_generation = 0; self._page_reading = False
        self._render_generation = 0
        self._follow_next_render = False
        self._tail_signature = ""
        self._tail_ids: set[str] = set()
        self._rendered_ids: set[str] = set()
        self.positions: dict[str, int] = {}; self._restore_position: int | None = None
        layout = QVBoxLayout(self); layout.setContentsMargins(28 if not compact else 12, 24 if not compact else 12, 28 if not compact else 12, 20 if not compact else 12)
        layout.setSpacing(14)
        top = QHBoxLayout(); self.avatar = text_label("◈"); self.avatar.setFixedSize(42, 42); top.addWidget(self.avatar)
        self.avatar.setObjectName('chat_avatar')
        from qfluentwidgets import TransparentPushButton, FluentIcon
        self.title: QLabel | TransparentPushButton
        session_button = TransparentPushButton('日常聊天', self)
        font = session_button.font(); font.setPointSize(17); font.setWeight(QFont.Weight.DemiBold); session_button.setFont(font)
        session_button.setIcon(FluentIcon.CHEVRON_DOWN_MED)
        session_button.setToolTip('选择或管理当前角色的会话')
        session_button.clicked.connect(self.directory_requested.emit)
        self.title = session_button
        self.title.setMinimumWidth(0); self.title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        top.addWidget(self.title); top.addStretch(1)
        if not compact:
            records = QPushButton("执行记录"); records.clicked.connect(self.execution_requested.emit); top.addWidget(records)
        if compact:
            expand = QPushButton("展开"); expand.clicked.connect(lambda: self.expand_requested.emit(self.conversation_id, self.task_id)); top.addWidget(expand)
        layout.addLayout(top)
        self.conversation_row = QWidget(); switcher = QHBoxLayout(self.conversation_row); switcher.setContentsMargins(0, 0, 0, 0)
        self.selector_label = text_label("切换会话"); self.selector_label.setWordWrap(False)
        switcher.addWidget(self.selector_label)
        self.selector = ArrowComboBox(); self.selector.setObjectName("conversation_selector")
        self.selector.setMinimumWidth(120)
        self.selector.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.selector.setPlaceholderText("正在读取会话…"); self.selector.setAccessibleName("切换会话")
        self.selector_label.setBuddy(self.selector); switcher.addWidget(self.selector, 1)
        layout.addWidget(self.conversation_row)
        self.conversation_row.setVisible(not compact)
        self.status = text_label()
        layout.addWidget(self.status)
        self.body = QWidget(); self.messages = QVBoxLayout(self.body); self.messages.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.messages.setSpacing(18)
        self.body.setMaximumWidth(780)
        self.area = scroll(self.body); self.area.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop); layout.addWidget(self.area, 1)
        self.older = QPushButton("加载更早记录"); self.older.clicked.connect(self._load_older); self.older.hide()
        self.latest_button = QPushButton("返回最新消息"); self.latest_button.hide(); self.latest_button.clicked.connect(self._latest); layout.addWidget(self.latest_button)
        self.new_message = ScrollToBottomButton(); self.new_message.setObjectName("chat_scroll_latest"); self.new_message.setAccessibleName("有新消息，回到底部")
        self.new_message.setFixedSize(36 if compact else 52, 36 if compact else 52)
        self.new_message.hide()
        self.new_message.clicked.connect(self._new_messages); self.new_message.setParent(self.area.viewport())
        self.area.viewport().installEventFilter(self)
        self.area.verticalScrollBar().valueChanged.connect(self._scroll_changed)
        self.composer = QFrame(); self.composer.setObjectName("studio_composer")
        self.composer.setMaximumWidth(780)
        composer_layout = QVBoxLayout(self.composer)
        composer_layout.setContentsMargins(14, 12, 14, 10)
        self.input = MessageInput(); self.input.setObjectName("chat_input")
        self.input.setFixedHeight(54 if compact else 76)
        from qfluentwidgets import setCustomStyleSheet
        setCustomStyleSheet(self.input,
            'MessageInput {background:transparent; border:none; border-radius:0;}',
            'MessageInput {background:transparent; border:none; border-radius:0;}')
        composer_layout.addWidget(self.input)
        row = QHBoxLayout(); self.feedback = notice_label(); row.addWidget(self.feedback, 1)
        row.addStretch(1)
        self.send = QPushButton("发送"); self.send.setFixedWidth(72); self.send.setObjectName("primary"); row.addWidget(self.send)
        composer_layout.addLayout(row)
        compose_row = QHBoxLayout(); compose_row.addStretch(1); compose_row.addWidget(self.composer, 20); compose_row.addStretch(1)
        layout.addLayout(compose_row)
        self.input.textChanged.connect(self._edited); self.input.send_requested.connect(self._send); self.send.clicked.connect(self._send)
        self.selector.currentIndexChanged.connect(self._selected)
        coordinator.conversations_changed.connect(self._directory); coordinator.timeline_changed.connect(self._timeline)
        coordinator.task_changed.connect(self._task_reply_changed)
        coordinator.draft_changed.connect(self._draft); coordinator.ready_changed.connect(self._ready)
        coordinator.notice.connect(self.feedback.setText)
        coordinator.expand_requested.connect(self._expand)
        if hasattr(coordinator.bridge, "privacy_changed"): coordinator.bridge.privacy_changed.connect(self._privacy)
        if hasattr(coordinator, "appearance"):
            coordinator.appearance.image_changed.connect(self._avatar)
            self._avatar("character_avatar", coordinator.appearance.images.get("character_avatar"))
        if coordinator.preferences is not None and hasattr(coordinator.preferences, "changed"):
            coordinator.preferences.changed.connect(self._display_names_changed)
        self._directory(); self._ready()

    def set_selector_visible(self, visible: bool) -> None:
        """The main window controls its selector row; compact chat uses the title menu."""
        self.conversation_row.setVisible(visible and not self.compact)

    def _avatar(self, slot: str, pixmap: Any) -> None:
        if slot not in {"user_avatar", "character_avatar"}: return
        if slot == "character_avatar": self._set_avatar(self.avatar, slot, pixmap, 42)
        # Only visit the active page; retired frames await deferred deletion.
        for index in range(self.messages.count()):
            layout_item = self.messages.itemAt(index)
            frame = layout_item.widget() if layout_item is not None else None
            label = frame.findChild(QLabel, "message_" + slot) if frame is not None else None
            if label is not None: self._set_avatar(label, slot, pixmap, 24)

    def _display_names_changed(self, key: str, value: Any) -> None:
        if key in {"user_display_name", "character_display_name"}:
            self._signature = None
            self._timeline(self.conversation_id)

    def _display_name(self, slot: str) -> str:
        preferences = self.coordinator.preferences
        if preferences is None: return "你" if slot == "user_avatar" else "Deskpal"
        return (preferences.user_display_name if slot == "user_avatar"
                else preferences.character_display_name)

    @staticmethod
    def _set_avatar(label: QLabel, slot: str, pixmap: Any, edge: int) -> None:
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            label.setPixmap(pixmap.scaled(edge, edge, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation))
            return
        icon = ChatView._avatar_pixmaps.get(slot)
        if icon is None:
            filename = "user-dog.png" if slot == "user_avatar" else "deskpal-cat.png"
            # Generated files have transparent margins; crop once so the icon
            # remains legible at the small size used beside chat messages.
            crop = (225, 63, 946, 848) if slot == "user_avatar" else (195, 20, 1269, 972)
            source = QPixmap(str(Path(__file__).parent / "assets" / "avatars" / filename))
            icon = source.copy(*crop) if not source.isNull() else QPixmap()
            ChatView._avatar_pixmaps[slot] = icon
        if icon.isNull():
            label.clear(); label.setText("◈")
            return
        scaled = icon.scaled(edge, edge, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        if slot == "character_avatar":
            shifted = QPixmap(edge, edge); shifted.fill(Qt.GlobalColor.transparent)
            painter = QPainter(shifted)
            offset = round(edge * .08)
            painter.drawPixmap((edge - scaled.width()) // 2 + offset,
                               (edge - scaled.height()) // 2, scaled)
            painter.end(); label.setPixmap(shifted)
        else:
            label.setPixmap(scaled)

    def _expand(self, conversation_id: str, task_id: str) -> None:
        if self.isVisible() and (conversation_id == self.conversation_id or not conversation_id):
            self.expand_requested.emit(conversation_id or self.conversation_id, task_id)

    def _directory(self) -> None:
        selected = self.conversation_id
        self.selector.blockSignals(True); self.selector.clear()
        for identity, item in self.coordinator.conversations.items():
            self.selector.addItem(str(item.get("title") or "专项会话"), identity)
        index = self.selector.findData(selected or self.coordinator.default_id)
        self.selector.setCurrentIndex(index); self.selector.blockSignals(False)
        self.selector.setEnabled(self.selector.count() > 0)
        self.selector.setToolTip(self.selector.currentText() or "正在读取会话目录")
        if not selected or selected not in self.coordinator.conversations:
            if self.coordinator.default_id:
                self.set_conversation(self.coordinator.default_id)
        elif index >= 0:
            self.title.setText(str(self.coordinator.conversations[selected].get("title", "聊天")))
        self._ready()

    def _selected(self, index: int) -> None:
        identity = str(self.selector.currentData() or "")
        if identity:
            self.set_conversation(identity); self.conversation_selected.emit(identity)

    def show_default(self) -> None:
        if self.coordinator.default_id:
            self.set_conversation(self.coordinator.default_id)
        else:
            self.coordinator.refresh_directory()

    def set_conversation(self, conversation_id: str, task_id: str | None = None) -> None:
        if self.conversation_id != conversation_id:
            if self.conversation_id: self.positions[self.conversation_id] = self.area.verticalScrollBar().value()
            self._restore_position = self.positions.get(conversation_id)
            if self._restore_position is None: self._follow_next_render = True
        self.conversation_id, self.task_id = conversation_id, task_id or ""
        self._drop_history()
        self._signature = None
        self.title.setText(str(self.coordinator.conversations.get(conversation_id, {}).get("title", "聊天")))
        self.selector.blockSignals(True); self.selector.setCurrentIndex(self.selector.findData(conversation_id)); self.selector.blockSignals(False)
        self.selector.setToolTip(self.selector.currentText() or self.title.text())
        self._draft(conversation_id, self.coordinator.draft(conversation_id).text, 0)
        self.coordinator.watch(self, conversation_id, self.isVisible()); self._timeline(conversation_id)
        self._ready()
        if task_id:
            self._locate(task_id)
            self.coordinator.review(task_id)

    def _drop_history(self) -> None:
        self._page_generation += 1; self._page_reading = False; self._history_items = None
        self._history_cursor = None; self._history_more = False
        self._tail_signature = ""
        self._tail_ids.clear(); self._rendered_ids.clear(); self.new_message.hide()

    def _latest(self) -> None:
        self._drop_history(); self._signature = None; self._restore_position = None
        self.coordinator.latest(self.conversation_id); self._timeline(self.conversation_id); self._bottom()

    def _new_messages(self) -> None:
        if self._history_items is not None: self._latest()
        else: self._bottom()

    def _load_older(self) -> None:
        if self._page_reading or not self.coordinator.available: return
        before = self._history_cursor if self._history_items is not None else self.coordinator.cursors.get(self.conversation_id)
        if type(before) is int:
            self._page_generation += 1; self._read_history_page(before, self._page_generation)

    def _read_history_page(self, before: int, generation: int) -> None:
        self._page_reading = True; identity = self.conversation_id
        def done(data: dict[str, Any]) -> None:
            if generation != self._page_generation or identity != self.conversation_id or not self.coordinator.available: return
            self._page_reading = False
            if "_error" in data:
                self.feedback.setText("历史读取失败，当前页面已保留；可以重新加载。"); return
            self._history_items = list(data.get("items", []))[:50]
            self._tail_signature = repr(self.coordinator.timelines.get(identity, []))
            self._tail_ids = self._message_ids(self.coordinator.timelines.get(identity, []))
            self._history_cursor = data.get("next_cursor"); self._history_more = bool(data.get("has_more"))
            for item in self._history_items:
                if item.get("kind") == "task_card" and item.get("visible", True): self.coordinator.review(str(item.get("task_id") or ""))
            self._signature = None; self._timeline(identity)
        self.coordinator.read_page(identity, before, done, f"page:{id(self)}:{generation}")

    def _locate(self, task_id: str) -> None:
        self._page_generation += 1; generation = self._page_generation; identity = self.conversation_id
        self._page_reading = True
        def done(data: dict[str, Any]) -> None:
            if generation != self._page_generation or identity != self.conversation_id or not self.coordinator.available: return
            self._page_reading = False
            if "_error" in data or type(data.get("before")) is not int:
                self.feedback.setText("原消息无法定位，可能已清理；当前页面已保留。"); return
            self._read_history_page(data["before"], generation)
        self.coordinator.locate(identity, task_id, done, f"location:{id(self)}:{generation}")

    def _load_body(self, item_id: str, offset: int) -> None:
        if self._history_items is None:
            self.coordinator.load_body(self.conversation_id, item_id, offset); return
        generation = self._page_generation; identity = self.conversation_id
        def done(data: dict[str, Any]) -> None:
            if generation != self._page_generation or self._history_items is None: return
            for item in self._history_items:
                if item.get("id") == item_id:
                    body = str(data.get("body", "")); item.update(body=body, body_start=offset, body_truncated=bool(data.get("has_more")), body_offset=offset + len(body))
            self._timeline(identity)
        self.coordinator._read(f"history-body:{id(self)}:{item_id}", "conversation_item", {"id": identity, "item_id": item_id, "offset": offset, "limit": 32768}, done)

    def focus_input(self) -> None:
        self.input.setFocus(Qt.FocusReason.OtherFocusReason)

    def _edited(self) -> None:
        if not self._populating and self.conversation_id:
            self._draft_rejected = not self.coordinator.edit_draft(self.conversation_id, self.input.toPlainText())
            self._ready()

    def _draft(self, identity: str, text: str, revision: int) -> None:
        if identity == self.conversation_id or not identity:
            self._draft_rejected = False
            if self.input.toPlainText() != text:
                self._populating = True; self.input.setPlainText(text); self._populating = False
            self._ready()

    def _send(self) -> None:
        if self._draft_rejected:
            self.feedback.setText("超出草稿容量的新输入未保存；当前显示原草稿。请先编辑或释放容量后再发送。"); return
        previous_submissions = len(self.coordinator.submissions)
        self._follow_next_render = True
        self.coordinator.submit(self.conversation_id)
        if len(self.coordinator.submissions) == previous_submissions:
            self._follow_next_render = False

    def _ready(self) -> None:
        if not self.coordinator.available: self._drop_history()
        conversation = self.coordinator.conversations.get(self.conversation_id, {})
        working = any(item.get("conversation_id") == self.conversation_id for item in self.coordinator.submissions.values())
        self.input.set_context_placeholder("可以继续补充要求…  Enter 发送，Shift + Enter 换行" if working
                                           else "写点什么…  Enter 发送，Shift + Enter 换行")
        archived = bool(conversation.get("archived_at") or conversation.get("archived"))
        self.input.setReadOnly(archived or not self.coordinator.available)
        ready = self.coordinator.available and self.coordinator.model_ready and not archived and not self._draft_rejected
        self.send.setEnabled(ready)
        message = ("新增输入超过草稿容量；当前显示原草稿，请先编辑或释放容量。" if self._draft_rejected
                   else "这段会话已归档，恢复后可继续聊天；草稿会保留。" if archived
                   else "" if ready else "本地记录可以浏览；模型连接尚未就绪，请从设置完成配置。")
        self.status.setText(message); self.status.setVisible(bool(message))

    @staticmethod
    def _message_ids(items: list[dict[str, Any]]) -> set[str]:
        return {str(item.get("id") or item.get("sequence") or item.get("task_id") or "")
                for item in items if not item.get("redacted_at") and item.get("visible") is not False
                and (item.get("body") or item.get("kind") == "task_card")} - {""}

    def _task_reply_changed(self, task_id: str) -> None:
        if any(item.get("task_id") == task_id and item.get("kind") == "assistant_message"
               for item in (self._history_items if self._history_items is not None else self.coordinator.timelines.get(self.conversation_id, []))):
            self._timeline(self.conversation_id)

    def _timeline(self, identity: str) -> None:
        if identity and identity != self.conversation_id:
            return
        self._ready()
        if self._history_items is not None:
            tail = repr(self.coordinator.timelines.get(self.conversation_id, []))
            tail_ids = self._message_ids(self.coordinator.timelines.get(self.conversation_id, []))
            self._tail_signature = tail; self._tail_ids = tail_ids
        items = self._history_items if self._history_items is not None else self.coordinator.timelines.get(self.conversation_id, [])
        pending = [value for value in self.coordinator.submissions.values() if value["conversation_id"] == self.conversation_id]
        replies: dict[str, str] = {}
        for item in items:
            if item.get("kind") != "assistant_message" or item.get("body_truncated") or item.get("body_start", 0):
                continue
            review = self.coordinator.reviews.get(str(item.get("task_id") or ""), {})
            result = review.get("task", {}).get("result")
            if isinstance(result, dict) and isinstance(result.get("tool_results"), list):
                facts = [fact for fact in result["tool_results"] if isinstance(fact, dict)]
                reply = legacy_chat_reply(str(item.get("body", "")), result.get("response"), facts)
                if reply is not None:
                    replies[str(item["id"])] = reply
        signature = repr((items, pending, replies))
        if self._signature == signature:
            return
        rendered_ids = self._message_ids(items)
        self._rendered_ids = rendered_ids
        self._signature = signature
        self._render_generation += 1
        bar = self.area.verticalScrollBar()
        follow = self._follow_next_render or (bar.maximum() > 0 and bar.maximum() - bar.value() < 50)
        self._follow_next_render = False
        position = bar.value()
        while self.messages.count():
            layout_item = self.messages.takeAt(0)
            retired_widget = layout_item.widget() if layout_item is not None else None
            if retired_widget is self.older:
                continue
            if retired_widget is not None:
                if isinstance(retired_widget, TaskCard): retired_widget.retire()
                retired_widget.hide(); retired_widget.deleteLater()
        self.messages.addWidget(self.older)
        redaction_shown = False
        for item in items:
            if item.get("redacted_at"):
                if not redaction_shown:
                    removed = text_label("部分聊天记录已因遗忘操作清理；这些消息和相关任务正文不再显示。")
                    removed.setObjectName("chat_redaction_notice"); self.messages.addWidget(removed)
                    redaction_shown = True
                continue
            if item.get("visible") is False:
                continue
            kind = str(item.get("kind", ""))
            if kind == "task_card":
                task_id = str(item.get("task_id", ""))
                card = TaskCard(self.coordinator, task_id, self.compact); self.messages.addWidget(card)
                if self.task_id == task_id:
                    def locate_card(card: TaskCard = card) -> None:
                        self.area.ensureWidgetVisible(card)
                    self._queue_scroll(locate_card, card)
                continue
            body = replies.get(str(item.get("id", "")), str(item.get("body", "")))
            if not body:
                continue
            if kind == "system_notice":
                self.messages.addWidget(text_label("系统提示\n" + body))
                if item.get("has_execution_record"):
                    if self.compact:
                        self.messages.addWidget(text_label("执行记录可在主窗口查看。"))
                    else:
                        records = QPushButton("查看执行记录")
                        records.clicked.connect(lambda checked=False, task_id=str(item["task_id"]):
                                                self.coordinator.tool_results_requested.emit(task_id))
                        self.messages.addWidget(records)
                continue
            frame = QFrame(); frame.setObjectName("user_message" if kind in {"user_message", "user"} else "message")
            layout = QVBoxLayout(frame); layout.setContentsMargins(16, 12, 16, 12); layout.setSpacing(8)
            author = QHBoxLayout()
            slot = "user_avatar" if kind in {"user_message", "user"} else "character_avatar"
            avatar = text_label(); avatar.setObjectName("message_" + slot); avatar.setFixedSize(24, 24)
            avatar.setAlignment(Qt.AlignmentFlag.AlignCenter); avatar.setAccessibleName("用户头像" if slot == "user_avatar" else "角色头像")
            self._set_avatar(avatar, slot, self.coordinator.appearance.images.get(slot), 24)
            nickname = text_label(self._display_name(slot)); nickname.setObjectName("message_author")
            if slot == "user_avatar":
                author.addStretch(1); author.addWidget(nickname); author.addWidget(avatar)
            else:
                author.addWidget(avatar); author.addWidget(nickname); author.addStretch(1)
            layout.addLayout(author)
            body_label = text_label(body); body_label.setObjectName("message_body")
            layout.addWidget(body_label)
            if item.get("body_truncated"):
                more = QPushButton("读取消息下一段")
                offset = int(item.get("body_offset", len(body)))
                more.clicked.connect(lambda checked=False, item_id=str(item["id"]), offset=offset: self._load_body(item_id, offset))
                layout.addWidget(more)
            if item.get("body_start", 0):
                previous = QPushButton("读取消息上一段")
                previous.clicked.connect(lambda checked=False, item_id=str(item["id"]), offset=max(0, int(item.get("body_start", 0)) - 32768): self._load_body(item_id, offset))
                layout.addWidget(previous)
            if slot == "user_avatar":
                frame.setMaximumWidth(620)
                bubble_row = QWidget()
                bubble_layout = QHBoxLayout(bubble_row); bubble_layout.setContentsMargins(0, 0, 0, 0)
                bubble_layout.addStretch(1); bubble_layout.addWidget(frame, 4)
                self.messages.addWidget(bubble_row)
            else:
                self.messages.addWidget(frame)
        for item in pending:
            self.messages.addWidget(text_label(item["request"] + "\n" + item["state"]))
            check = QPushButton("使用原命令重试" if item.get("retryable") else "核查受理结果"); check.clicked.connect(lambda checked=False, command=item["command_id"]: self.coordinator.retry_submission(command)); self.messages.addWidget(check)
        if not items and not pending:
            empty = "欢迎回来。这里会保存我们的日常聊天。" if self.conversation_id == self.coordinator.default_id else "这段会话还没有消息。可以从这个主题开始聊。"
            self.messages.addWidget(text_label(empty)); self.new_message.hide()
        self.older.setVisible(self._history_more if self._history_items is not None else self.coordinator.more.get(self.conversation_id, False))
        self.latest_button.setVisible(self._history_items is not None)
        if self._restore_position is not None:
            desired = self._restore_position; self._restore_position = None
            self._queue_scroll(lambda: bar.setValue(desired))
        elif follow:
            self._queue_scroll(self._bottom)
        else:
            self._queue_scroll(lambda: bar.setValue(position))

    def _queue_scroll(self, callback: Callable[[], None], context: QObject | None = None) -> None:
        identity = self.conversation_id
        page_generation, render_generation = self._page_generation, self._render_generation
        def apply() -> None:
            if (identity == self.conversation_id and page_generation == self._page_generation
                    and render_generation == self._render_generation):
                callback()
                self._scroll_changed(self.area.verticalScrollBar().value())
        # Qt drops the queued functor when its widget is destroyed. A redraw also
        # retires the old layout's scroll intents while this view remains alive.
        def after_layout() -> None:
            QTimer.singleShot(0, context if context is not None else self, apply)
        QTimer.singleShot(0, context if context is not None else self, after_layout)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.area.viewport() and event.type() == QEvent.Type.Resize:
            self._position_new_message()
        return super().eventFilter(watched, event)

    def _position_new_message(self) -> None:
        viewport = self.area.viewport()
        self.new_message.move(max(8, (viewport.width() - self.new_message.width()) // 2),
                              max(8, viewport.height() - self.new_message.height() - 16))
        self.new_message.raise_()

    def _scroll_changed(self, value: int) -> None:
        bar = self.area.verticalScrollBar()
        self.new_message.setVisible(bar.maximum() - value >= 120)
        self._position_new_message()

    def _privacy(self, epoch: int = 0) -> None:
        self._drop_history()
        self.positions.clear(); self._restore_position = None; self.conversation_id = ""; self.task_id = ""; self.title.setText("聊天")
        self.input.clear(); self._signature = None; self.coordinator.watch(self, "", False); self._timeline("")

    def _bottom(self) -> None:
        self.area.verticalScrollBar().setValue(self.area.verticalScrollBar().maximum()); self.new_message.hide()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event); self.coordinator.watch(self, self.conversation_id, True)

    def hideEvent(self, event: QHideEvent) -> None:
        self.coordinator.watch(self, self.conversation_id, False); super().hideEvent(event)
