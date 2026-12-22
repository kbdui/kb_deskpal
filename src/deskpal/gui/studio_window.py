"""Production workbench and pet chat built from the approved Studio design."""

import base64
from importlib import resources
import os
from pathlib import Path
import sys
from typing import Any

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QProcess, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QPixmap
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from deskpal.response.templates import legacy_chat_reply

from .channel import Channel
from .conversation import ChatCoordinator
from .pet_window import clamp_position
from .preferences import GuiPreferences
from .startup import StartupRegistration
from .studio_surface import StudioSurface
from .records import operation_records, studio_operation_records

PAGES = ("chat", "plans", "memory", "plugins", "settings", "activity")
SETTINGS = ("role", "appearance", "notifications", "data", "model", "mobile", "proactive")
SLOTS = {"role": "character_avatar", "user": "user_avatar", "pet": "pet_main",
         "pet_thinking": "pet_thinking", "pet_focused": "pet_focused",
         "pet_pleased": "pet_pleased", "pet_alert": "pet_alert"}
PET_EXPRESSIONS = {"pet": "neutral", "pet_thinking": "thinking", "pet_focused": "focused",
                   "pet_pleased": "pleased", "pet_alert": "alert"}
PREFERENCES = (
    "theme", "pet_visible", "pet_enabled", "pet_scale", "pet_on_top", "close_to_tray",
    "notifications_enabled", "user_display_name", "character_display_name",
    "execution_width",
)
ACTIVE_TASKS = ["Created", "Planning", "Running", "Waiting", "NeedsReview", "AwaitingInput", "Paused", "Uncertain"]


def png_url(data: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii") if data else ""


def pixmap_url(pixmap: QPixmap) -> str:
    if pixmap.isNull():
        return ""
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    return png_url(bytes(data.data()))


def scheduled_from_review(review: dict[str, Any]) -> list[dict[str, Any]]:
    """Cards cite successful tool output, never planned parameters."""
    events = []
    for record in operation_records(review):
        result = record.get("result") or {}
        if result.get("success") is not True or result.get("tool_name") not in {"calendar_create", "calendar_update", "timer_create"}:
            continue
        output = result.get("output")
        if not isinstance(output, dict):
            continue
        item = output.get("entry", output.get("timer", output))
        if not isinstance(item, dict) or not item.get("id") or not (item.get("start_at") or item.get("due_at")):
            continue
        events.append({**item, "title": item.get("title") or item.get("label") or "安排"})
    return events


class StudioChatSurface(StudioSurface):
    """Shared chat presentation with independently selected session and scroll history."""
    expand_requested = Signal(str, str)

    def __init__(self, coordinator: ChatCoordinator, mode: str) -> None:
        super().__init__()
        self.chat_coordinator = coordinator
        self.mode = mode
        self.identity = ""
        self.route = "chat"
        self.history: list[dict[str, Any]] = []
        self.history_cursor: int | None = None
        self.history_reading = False
        self.generation = 0
        self.selected_task = ""
        self.attached = False
        self.port.action.connect(self._action)
        self.port.attached.connect(self._attach)
        coordinator.conversations_changed.connect(self._directory)
        coordinator.timeline_changed.connect(self._timeline)
        coordinator.task_changed.connect(self._task_changed)
        coordinator.ready_changed.connect(self._push_chat)
        coordinator.draft_changed.connect(self._draft)
        coordinator.flush_requested.connect(self.port.flush)
        coordinator.message_accepted.connect(self._message_accepted)
        coordinator.notice.connect(self._toast)
        coordinator.appearance.image_changed.connect(self._image)
        coordinator.bridge.privacy_changed.connect(self._privacy)
        self._choosing_file = False
        self._upload_reads: dict[str, tuple[str, str]] = {}
        coordinator.bridge.image_reply.connect(self._upload_reply)
        if coordinator.preferences is not None:
            coordinator.preferences.changed.connect(self._prefs)

    def _attach(self) -> None:
        self.attached = True
        self.port.publish("init", {"mode": self.mode, "prefs": self._preference_data(),
                                   "lifecycle": self.chat_coordinator.bridge.state})
        for slot, pixmap in self.chat_coordinator.appearance.images.items():
            self._image(slot, pixmap)
        self._directory()

    def _preference_data(self) -> dict[str, Any]:
        p = self.chat_coordinator.preferences
        density = str(QSettings().value("gui/studio_density", "comfortable"))
        return {**{key: getattr(p, key, None) for key in PREFERENCES}, "density": density}

    def _prefs(self, *_: Any) -> None:
        if self.attached:
            self.port.publish("prefs", self._preference_data())

    def _image(self, slot: str, pixmap: QPixmap) -> None:
        key = next((key for key, value in SLOTS.items() if value == slot), None)
        if self.attached and key:
            self.port.publish("image", {"key": key, "url": pixmap_url(pixmap)})

    def _toast(self, text: str) -> None:
        if self.attached and text:
            self.port.publish("toast", text)

    def _watch(self) -> None:
        self.chat_coordinator.watch(self, self.identity, self.isVisible() and self.route == "chat")

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._watch()

    def hideEvent(self, event: Any) -> None:
        self.port.flush.emit()
        super().hideEvent(event)
        self._watch()

    def _directory(self) -> None:
        if not self.identity and self.chat_coordinator.default_id:
            self._select(self.chat_coordinator.default_id)
        else:
            self._push_chat()

    def _select(self, identity: str) -> None:
        if identity != self.identity:
            self.port.flush.emit()
            self.identity = identity
            self._reset_history()
            self._close_records()
        self._watch()
        self._push_chat()

    def _reset_history(self) -> None:
        self.generation += 1
        self.history = []
        self.history_cursor = None
        self.history_reading = False

    def _close_records(self) -> None:
        self.selected_task = ""
        self.chat_coordinator.watch_review(id(self), None)

    def _items(self) -> list[dict[str, Any]]:
        latest = self.chat_coordinator.timelines.get(self.identity, [])
        by_id = {row.get("id"): row for row in [*self.history, *latest]}
        return sorted(by_id.values(), key=lambda row: row.get("sequence", 0))

    def _visible_tasks(self) -> set[str]:
        return {str(row["task_id"]) for row in self._items() if row.get("task_id") and row.get("visible") is not False}

    def _push_chat(self, *, prepend: bool = False, locate: str = "") -> None:
        if not self.attached:
            return
        c = self.chat_coordinator
        identity = self.identity
        selected = c.conversations.get(identity, {})
        items = self._items()
        ids = self._visible_tasks()
        if self.selected_task:
            ids.add(self.selected_task)
        reviews: dict[str, dict[str, Any]] = {}
        events: dict[str, list[dict[str, Any]]] = {}
        for task in ids:
            if task in c.reviews:
                review = c.reviews[task]
                reviews[task] = {"review": review, "grants": sorted(c.grants.get(task, [])),
                                 "pending": task in c.task_pending}
                if task == self.selected_task:
                    reviews[task]["records"] = studio_operation_records(review)
                events[task] = scheduled_from_review(review)
        submissions = [{key: item.get(key) for key in ("request", "state", "retryable", "returned", "uploads")} | {"command_id": command}
                       for command, item in c.submissions.items() if item["conversation_id"] == identity]
        display_items = []
        for item in items:
            result = c.reviews.get(str(item.get("task_id", "")), {}).get("task", {}).get("result")
            if (item.get("id") == str(item.get('task_id')) + ':assistant_message' and item.get("kind") == "assistant_message" and not item.get("body_truncated")
                    and not item.get("body_start") and isinstance(result, dict)
                    and isinstance(result.get("tool_results"), list)):
                facts = [fact for fact in result["tool_results"] if isinstance(fact, dict)]
                text = legacy_chat_reply(str(item.get("body", "")), result.get("response"), facts)
                if text is not None:
                    item = {**item, "body": text}
            display_items.append(item)
        payload = {
            "id": identity, "default": c.default_id, "title": selected.get("title"), "items": display_items,
            "files": [f.meta() for f in c.uploads.files.get(identity, ())],
            "readingFiles": identity in c.uploads.busy,
            "sessions": [{"id": key, "title": item.get("title") or "未命名会话",
                          "archived": bool(item.get("archived_at") or item.get("archived"))}
                         for key, item in c.conversations.items()],
            "moreSessions": c.directory_more, "archived": c.archived, "submissions": submissions,
            "sessionArchived": bool(selected.get("archived_at") or selected.get("archived")),
            "awaitingInput": selected.get('awaiting_input', []),
            "reviews": reviews, "events": events, "available": c.available and bool(identity),
            "modelReady": c.model_ready, "canSend": bool(c.available and c.model_ready and identity and
                not (selected.get("archived_at") or selected.get("archived") or selected.get("deleted_at"))),
            "working": any(row["review"].get("status") in {"Created", "Planning", "Running", "AwaitingInput"}
                           for row in reviews.values()),
            "more": bool(self.history_cursor) if self.history else c.more.get(identity, False),
            "history": bool(self.history), "prepend": prepend, "locate": locate,
        }
        self.port.chat(payload, c.draft(identity) if identity else None)

    def _timeline(self, identity: str) -> None:
        if identity == self.identity:
            coordinator = self.chat_coordinator
            # A successful scheduling call may hide its task card. Keep recent
            # reply reviews available for confirmed event cards and the sidebar.
            if self.mode == "main" and self.route == "chat":
                candidates = dict.fromkeys(row.get("task_id") for row in reversed(
                    coordinator.timelines.get(identity, [])) if row.get("task_id"))
                for task in list(candidates)[:12]:
                    if task not in coordinator.reviews:
                        coordinator.review(task)
            self._push_chat()

    def _task_changed(self, identity: str) -> None:
        if identity == self.selected_task or identity in self._visible_tasks():
            self._push_chat()

    def _draft(self, identity: str, text: str, revision: int) -> None:
        if self.attached and identity == self.identity:
            self.port.publish("draft", {"id": identity, "text": text, "revision": revision})

    def _message_accepted(self, identity: str, task: str, revision: int) -> None:
        if self.attached:
            self.port.publish('message-accepted', dict(id=identity, task=task, revision=revision))

    def _privacy(self, *_: Any) -> None:
        self._upload_reads.clear()
        self.identity = ""
        self._watch()
        self._reset_history()
        self._close_records()
        if self.attached:
            self.port.publish("clear", {})
        self._push_chat()

    def _read_history(self, before: int, task: str = "") -> None:
        identity = self.identity
        generation = self.generation
        self.history_reading = True

        def done(data: dict[str, Any]) -> None:
            if self.generation != generation or self.identity != identity:
                return
            self.history_reading = False
            if "_error" in data:
                self._toast("历史读取失败，请重试。")
                return
            incoming = list(data.get("items", []))
            # Keep at most 250 historical items per surface.
            self.history = (incoming + self.history)[:250]
            cursor = data.get("next_cursor")
            self.history_cursor = cursor if type(cursor) is int and data.get("has_more") and len(self.history) < 250 else None
            for row in incoming:
                if row.get("task_id") and row.get("kind") == "task_card" and row.get("visible", True):
                    self.chat_coordinator.review(str(row["task_id"]))
            self._push_chat(prepend=not task, locate=task)

        request = self.chat_coordinator.channel.send(
            "conversation_timeline", {"id": identity, "before": before, "limit": 50}, done)
        if request is None:
            self.history_reading = False

    def _locate(self, task: str) -> None:
        if task in self._visible_tasks():
            self._push_chat(locate=task)
            return
        generation = self.generation
        identity = self.identity

        def done(data: dict[str, Any]) -> None:
            if generation != self.generation or identity != self.identity:
                return
            cursor = data.get("before")
            if type(cursor) is int:
                self._read_history(cursor, task)
            else:
                self._toast("原消息暂时无法定位。")

        self.chat_coordinator.locate(identity, task, done, f"studio-locate:{id(self)}:{generation}")

    def _action(self, action: str, args: dict) -> None:
        c = self.chat_coordinator
        if action == "route":
            page = args.get("page")
            if self.mode == "main" and page in PAGES:
                self.route = page
                self._watch()
                if page != "chat":
                    self._close_records()
            return
        if action == "hide" and self.mode == "pet":
            self.hide()
            return
        if action == "expand-chat" and self.mode == "pet":
            self.expand_requested.emit(self.identity, "")
            return
        if not c.available:
            return
        if action.startswith("upload-") and self.identity:
            self._upload_action(action, args)
            return
        if action == "session" and args.get("id") in c.conversations:
            self._select(args["id"])
        elif action == "more-sessions":
            c.refresh_directory(True)
        elif action == "archived-sessions":
            c.archived = not c.archived
            c.refresh_directory()
        elif action == "new-session":
            title = str(args.get("title", "")).strip()
            if 0 < len(title) <= 120:
                c.create(title)
        elif action in {"rename", "archive-session", "delete-session", "clear-history"}:
            self._conversation_action(action, args)
        elif action in {"submit", "draft"} and args.get("id") == self.identity and self.identity:
            value = args.get("text")
            if isinstance(value, str):
                draft = c.draft(self.identity)
                if args.get("base", draft.revision) != draft.revision and draft.text != value:
                    self._toast("另一窗口已更新草稿，请核对内容后继续。")
                    self._draft(self.identity, draft.text, draft.revision)
                    return
                accepted = c.edit_draft(self.identity, value)
                if accepted and action == "submit":
                    c.submit(self.identity, target_task=str(args.get('target') or ''),
                             target_revision=args.get('revision'))
                    self._reset_history()
                    self._push_chat()
        elif action in {"retry", "recover"}:
            command = args.get("id")
            if command in c.submissions and c.submissions[command]["conversation_id"] == self.identity:
                if action == "recover":
                    c.recover_submission(command)
                else:
                    c.retry_submission(command)
        elif action == "older" and not self.history_reading:
            before = self.history_cursor if self.history else c.cursors.get(self.identity)
            if type(before) is int:
                self._read_history(before)
        elif action == "latest":
            self._reset_history()
            c.load(self.identity)
            self._push_chat()
        elif action == "message-part":
            self._load_message_part(args)
        elif action in {"attachment-open", "attachment-reveal", "chart-preview"}:
            self._workspace_attachment(action, args)
        elif action == "formatted-message":
            row = next((r for r in self._items() if r.get("id") == args.get("id")), None)
            if (row and row.get("kind") == "assistant_message" and row.get("visible") is not False
                    and not any(row.get(key) for key in ("redacted_at", "redacted", "scrubbed"))):
                self._preview(str(row.get("body", "")), bool(args.get("dark")))
        elif action == "copy-chat-code":
            text = args.get("text")
            if isinstance(text, str) and len(text) <= 65536:
                QApplication.clipboard().setText(text)
                self._toast("已复制代码。")
        elif action == "open-web-link":
            value = args.get("url")
            if isinstance(value, str) and 0 < len(value) <= 8192:
                url = QUrl(value, QUrl.ParsingMode.StrictMode)
                if url.isValid() and url.scheme() in {"https", "http"} and url.host() and not url.userInfo():
                    if not QDesktopServices.openUrl(url):
                        self._toast("浏览器无法打开这个链接。")
        elif action in {"records", "close-records"} and self.mode == "main":
            if action == "close-records":
                self._close_records()
            else:
                self._records(args.get("id"))
        elif action in {"task-action", "task-input", "grant"}:
            self._task_action(action, args)
        else:
            self._workbench_action(action, args)

    def _workbench_action(self, action: str, args: dict) -> None:
        pass

    def _preview(self, body: str, dark: bool) -> None:
        """WebEngine 只用于按需打开的复杂排版，不在工作台进程初始化。"""
        import json
        payload = json.dumps({"body": body, "dark": dark}, ensure_ascii=False).encode()
        if len(payload) >= 1_048_576:
            self._toast("消息过长，请分段查看。")
            return
        process = QProcess(self)
        process.setStandardOutputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())

        def deliver() -> None:
            process.write(payload)
            process.closeWriteChannel()

        def finished(code: int, *_: object) -> None:
            if code and self.attached and not process.property("closing"):
                self._toast("当前环境无法打开完整排版，仍可在聊天中阅读原文。")
            process.deleteLater()

        def stop() -> None:
            if process.state() != QProcess.ProcessState.NotRunning:
                process.setProperty("closing", True)
                process.kill()

        process.started.connect(deliver)
        process.finished.connect(finished)
        process.errorOccurred.connect(lambda err: finished(1) if err == QProcess.ProcessError.FailedToStart else None)
        clear = self.chat_coordinator.reviews_cleared
        clear.connect(stop)
        process.destroyed.connect(lambda: clear.disconnect(stop) if self.attached else None)
        process.start(sys.executable, ["-m", "deskpal.gui.rich_preview"])

    def _conversation_action(self, action: str, args: dict) -> None:
        c = self.chat_coordinator
        identity = args.get("id") if action == "clear-history" else args.get("id", self.identity)
        if identity not in c.conversations:
            return
        if action == "clear-history":
            c.remove_conversation(identity)
        elif identity != c.default_id:
            if action == "rename":
                title = str(args.get("title", "")).strip()
                if 0 < len(title) <= 120:
                    c.update_conversation(identity, title=title)
            elif action == "archive-session":
                item = c.conversations[identity]
                current = bool(item.get("archived_at") or item.get("archived"))
                archived = args.get("archived", not current)
                if type(archived) is bool and archived != current:
                    c.update_conversation(identity, archived=archived)
            elif action == "delete-session":
                c.remove_conversation(identity, True)
                if identity == self.identity:
                    self._select(c.default_id)

    def _load_message_part(self, args: dict) -> None:
        offset = args.get("offset")
        item_id = args.get("id")
        if not isinstance(item_id, str) or type(offset) is not int or offset < 0:
            return
        identity = self.identity
        c = self.chat_coordinator
        if not any(item.get("id") == item_id for item in self.history):
            if any(item.get("id") == item_id for item in c.timelines.get(identity, [])):
                c.load_body(identity, item_id, offset)
            return
        generation = self.generation

        def done(data: dict[str, Any]) -> None:
            if self.generation != generation or "_error" in data:
                return
            item = next((row for row in self.history if row.get("id") == item_id), None)
            if item is not None:
                value = data.get("item", data)
                body = str(value.get("body", ""))
                item.update(body=body, body_start=offset, body_truncated=data.get("has_more", False),
                            body_offset=data.get("next_offset") or offset + len(body))
                self._push_chat()

        c.channel.send("conversation_item", {"id": identity, "item_id": item_id, "offset": offset,
                                             "limit": 32768}, done)

    def _upload_action(self, action: str, args: dict) -> None:
        from deskpal.conversation.extract import FILTER
        key = self.identity
        drafts = self.chat_coordinator.uploads
        if action in {"upload-view", "upload-reuse", "upload-save"}:
            item, uid = args.get("item"), args.get("file")
            if not any(row["id"] == item and any(f["id"] == uid for f in row.get("uploads", ()))
                       for row in self._items()):
                return
            try:
                ticket = self.chat_coordinator.bridge.send_image("chat_upload",
                    dict(conversation=key, item=item, identity=uid))
                self._upload_reads[ticket] = (key, action)
            except (BufferError, ValueError):
                self._toast("附件暂时无法读取，请稍后重试。")
            return
        if action == "upload-pick":
            self._choosing_file = True
            try:
                paths, _ = QFileDialog.getOpenFileNames(self, "添加聊天附件", "", FILTER)
            finally:
                self._choosing_file = False
            if key == self.identity:
                drafts.load(key, paths)
        elif action == "upload-drop":
            urls = [QUrl(path) for path in args.get("urls", [])]
            if all(url.isLocalFile() and not url.host() for url in urls):
                drafts.load(key, [url.toLocalFile() for url in urls])
            else:
                self._toast("仅支持拖入本地文件。")
        elif action == "upload-paste":
            clipboard = QApplication.clipboard()
            mime = clipboard.mimeData()
            if mime is not None and mime.hasUrls() and all(url.isLocalFile() for url in mime.urls()):
                self._upload_action("upload-drop", {"urls": [url.toString() for url in mime.urls()]})
            elif mime is not None and mime.hasImage():
                drafts.load(key, image=clipboard.image())
            else:
                self.port.publish("paste-text", {})
        elif action in {"upload-remove", "upload-inspect"}:
            index = int(args.get("index", -1))
            files = drafts.files.get(key, ())
            if 0 <= index < len(files):
                if action == "upload-remove":
                    drafts.set(key, files[:index] + files[index+1:])
                else:
                    self._preview_upload(files[index])

    def _preview_upload(self, file) -> None:
        url = "data:" + file.mime + ";base64," + base64.b64encode(file.content).decode() if file.mime else ""
        self.port.publish("upload-preview", dict(name=file.name, text=file.text, url=url))

    def _upload_reply(self, reply: dict) -> None:
        pending = self._upload_reads.pop(reply.get("request_id"), None)
        if not pending or self.identity != pending[0]:
            return
        file = reply.get("upload")
        if not file:
            self._toast("附件已清理或暂不可用。")
        elif pending[1] == "upload-view":
            self._preview_upload(file)
        elif pending[1] == "upload-reuse":
            self.chat_coordinator.uploads.add(self.identity, (file,))
        else:
            from PySide6.QtCore import QSaveFile
            self._choosing_file = True
            try:
                target, _ = QFileDialog.getSaveFileName(self, "另存附件", file.name)
            finally:
                self._choosing_file = False
            if target and self.identity == pending[0]:
                out = QSaveFile(target)
                if not (out.open(QIODevice.WriteOnly) and out.write(file.content)==len(file.content) and out.commit()):
                    self._toast("附件未能保存。")

    def _workspace_attachment(self, action: str, args: dict) -> None:
        item_id, attachment_id = args.get("item_id"), args.get("attachment_id")
        if not isinstance(item_id, str) or not isinstance(attachment_id, str):
            return
        if not any(item.get("id") == item_id and any(file.get("id") == attachment_id for file in item.get("attachments", ()))
                   for item in self._items()):
            return
        identity = self.identity
        if action == "chart-preview":
            generation = self.generation

            def display(data: dict) -> None:
                if self.identity != identity or self.generation != generation or not self.attached:
                    return
                png = data.get("png")
                self.port.publish("chart-preview", {
                    "item": item_id, "file": attachment_id,
                    "url": "data:image/png;base64," + png if png else "",
                    "error": data.get("unavailable", "图表暂时无法加载。") if not png else "",
                })

            if not self.chat_coordinator.channel.send("workspace_chart_preview", {
                    "conversation_id": identity, "item_id": item_id, "attachment_id": attachment_id}, display):
                display({})
            return

        def ready(data: dict[str, Any]) -> None:
            if self.identity != identity or "_error" in data:
                return
            if data.get("unavailable"):
                self._toast(data["unavailable"])
                return
            path = Path(data["local_path"])
            if action == "attachment-open" and data.get("openable") is True:
                opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            elif action == "attachment-reveal" and sys.platform == "win32":
                explorer = QProcess()
                explorer.setProgram(str(Path(os.environ.get("SystemRoot", "C:/Windows")) / "explorer.exe"))
                explorer.setNativeArguments(f'/select,"{path}"')
                result = explorer.startDetached()
                opened = result[0] if isinstance(result, tuple) else result
            else:
                opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            if not opened:
                self._toast("系统未能打开这个文件位置。")

        self.chat_coordinator.channel.send("workspace_attachment_path", {"conversation_id": identity,
            "item_id": item_id, "attachment_id": attachment_id}, ready)

    def _records(self, selected: Any = None) -> None:
        c = self.chat_coordinator
        task = selected if selected in self._visible_tasks() else None
        if not task:
            task = next((row["task_id"] for row in reversed(self._items()) if row.get("task_id")
                         and row.get("visible") is not False and (operation_records(c.reviews.get(row["task_id"], {}))
                                                                  or row["task_id"] not in c.reviews)), "")
        self.selected_task = task
        c.watch_review(id(self), task or None)
        if task:
            c.review(task)
        self._push_chat()
        self.port.publish("record", {"id": task})

    def _task_action(self, action: str, args: dict) -> None:
        identity = args.get("id")
        c = self.chat_coordinator
        if identity not in self._visible_tasks() or identity in c.task_pending:
            return
        review = c.reviews.get(identity, {})
        if not review or review.get("task_revision") != args.get("revision"):
            self._toast("任务状态已经更新，请重新检查。")
            c.review(identity)
            return
        operation = args.get("action")
        if action == "grant":
            tool = args.get("tool")
            if (isinstance(tool, str) and tool in review.get("missing_permissions", {}).get("high_risk_tools", [])
                    and type(args.get("enabled")) is bool):
                c.set_grant(identity, tool, args["enabled"])
            return
        if action == "task-input":
            content = args.get("text", "")
            if not isinstance(content, str):
                return
            if operation == "review_uncertain" and operation in review.get("available_actions", []):
                verdict = args.get("verdict")
                if verdict in ("unknown", "occurred", "not_occurred"):
                    c.review_uncertain(identity, verdict, content)
            elif operation == "task_append_requirement" and content.strip() and review.get("status") in ACTIVE_TASKS:
                c.channel.send(operation, {"task_id": identity, "content": content},
                               lambda _: c.review(identity), mutation=True)
            return
        if operation not in review.get("available_actions", []):
            return
        if operation == "confirm":
            c.confirm(identity)
        elif operation in {"cancel", "reject_tools", "task_pause", "task_continue", "resume"}:
            c.task_action(identity, operation)
class StudioWindow(StudioChatSurface):
    close_requested = Signal()
    privacy_cleared = Signal()
    maintenance_requested = Signal()
    profiles_requested = Signal()
    settings_requested = Signal(str, dict, str)
    pet_requested = Signal()

    def __init__(self, bridge: Any, preferences: GuiPreferences) -> None:
        coordinator = ChatCoordinator(bridge, preferences=preferences)
        super().__init__(coordinator, "main")
        coordinator.setParent(self)
        self.bridge = bridge
        self.preferences = preferences
        self.operations = Channel(bridge, self)
        self.operations.notice.connect(self._toast)
        self.lifecycle = bridge.state
        self.defer_closed = False
        self._allow_close = False
        self._role_dirty = False
        self.setting_index = 0
        self.startup_registration: StartupRegistration | None = None
        self._pending_route: tuple[str, str] | None = None
        self._data: dict[str, dict] = {}
        self._settings_feedback: dict[str, Any] = {}
        self._load_versions: dict[str, int] = {}
        self._workspace_saving = False
        self._asset_generation = 0
        self._asset_image: str | None = None
        self._asset_pending: dict = {}
        self._appearance_read = False
        self._pet_preview_id: str | None = None
        self._pet_preview_key = "pet"
        self._quiet_pending = False
        self._quiet_target: dict[str, Any] | None = None
        self._quiet_last = (22 * 60, 8 * 60)
        self.profile_action = ""
        self.resize(1180, 800)
        self.setMinimumSize(420, 380)
        self.setWindowTitle("Deskpal")
        geometry = preferences.geometry
        if geometry:
            self.restoreGeometry(QByteArray(geometry))
        bridge.state_changed.connect(self.on_state_changed)
        bridge.image_reply.connect(self._asset_reply)
        coordinator.appearance.changed.connect(self._appearance_changed)
        coordinator.expand_requested.connect(self.open_conversation)
        self.load_studio()

    def _attach(self) -> None:
        super()._attach()
        self._appearance_changed()
        if self._settings_feedback:
            self.port.publish("settings-feedback", self._settings_feedback)
        if self._pending_route:
            self._show(*self._pending_route)

    def status_message(self, text: str) -> None:
        self.port.publish("state", {"state": self.lifecycle, "text": text})

    def settings_feedback(self, setting: str, text: str, *, busy: bool = False, error: bool = False) -> None:
        self._settings_feedback = {"setting": setting, "text": text, "busy": busy, "error": error}
        if self.attached:
            self.port.publish("settings-feedback", self._settings_feedback)

    def on_state_changed(self, state: str) -> None:
        if state == "Closed" and self.defer_closed:
            state = "Closing"
        self.lifecycle = state
        messages = {
            "Initializing": "正在打开角色档案…", "Closing": "正在安全关闭后台…",
            "StartupFailed": "后台打开失败。", "CleanupBlocked": "仍有隐私清理等待完成。",
        }
        if state == "Ready":
            self.chat_coordinator.appearance.refresh()
            if self.route != "chat":
                self._show(self.route, SETTINGS[self.setting_index])
        elif state in {"Closing", "Closed", "StartupFailed", "CleanupBlocked"}:
            self._privacy()
            if state == "CleanupBlocked":
                self.show_settings(3)
        self.status_message(messages.get(state, ""))
        if state == "Closed":
            self._allow_close = True
            self.close()

    def _privacy(self, *_: Any) -> None:
        self._data.clear()
        self._load_versions.clear()
        self.operations.invalidate()
        if self._settings_feedback.get("setting") == "model":
            self.settings_feedback("model", "")
        self._workspace_saving = False
        self._role_dirty = False
        self._asset_generation += 1
        self._asset_image = self._pet_preview_id = None
        self._asset_pending.clear()
        self._quiet_pending = False
        self._quiet_target = None
        super()._privacy()

    def _show(self, page: str, setting: str = "") -> None:
        self.route = page
        self._watch()
        self._pending_route = (page, setting)
        if self.attached:
            self.port.publish("route", {"page": page, "setting": setting})

    def set_page(self, index: int) -> None:
        page = PAGES[index]
        self._show(page, SETTINGS[self.setting_index] if page == "settings" else "")

    def show_settings(self, index: int) -> None:
        self.setting_index = index
        self._show("settings", SETTINGS[index])

    def open_conversation(self, identity: str, task_id: str | None = None) -> None:
        self._show("chat")
        self._select(self.chat_coordinator.default_id if identity in {"", "default"} else identity)
        if task_id:
            self._locate(task_id)

    def navigate_to(self, kind: str, identity: str) -> None:
        self.navigate(kind, identity)

    def navigate(self, kind: str, identity: str) -> None:
        if kind in {"conversation", "chat"}:
            self.open_conversation(identity)
        elif kind in {"task", "reminder"}:
            operation, key = ("task_review", "task_id") if kind == "task" else ("reminder_detail", "id")

            def done(data: dict[str, Any]) -> None:
                item = data.get("item", data)
                if item.get("conversation_id"):
                    self.open_conversation(item["conversation_id"], item.get("task_id"))
                elif "_error" not in data:
                    self._show("plans")
                    self._toast("已打开安排。此记录没有可定位的来源会话。")

            self.operations.send(operation, {key: identity}, done)

    def has_unsaved_content(self) -> bool:
        self.chat_coordinator.flush_requested.emit()
        return (self._role_dirty or bool(self.chat_coordinator.submissions) or bool(self._asset_pending) or
                bool(self.chat_coordinator.uploads.files or self.chat_coordinator.uploads.busy) or
                any(draft.text.strip() for draft in self.chat_coordinator.drafts.values()))

    def confirm_exit(self) -> bool:
        if not self.has_unsaved_content():
            return True
        return QMessageBox.question(self, "未保存的编辑", "放弃未发送的草稿和未保存的修改？",
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def request_exit(self) -> None:
        self.close_requested.emit()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.preferences.set_geometry(bytes(self.saveGeometry().data()))
        if self._allow_close:
            self.attached = False
            self.release_studio()
            event.accept()
        else:
            event.ignore()
            self.close_requested.emit()

    def _action(self, action: str, args: dict) -> None:
        if action == "route" and args.get("setting") in SETTINGS:
            self.setting_index = SETTINGS.index(args["setting"])
        if action == "cleanup" and self.lifecycle == "CleanupBlocked":
            self._cleanup()
            return
        super()._action(action, args)

    def _workbench_action(self, action: str, args: dict) -> None:
        if action == "load":
            self._load(args)
        elif action == "mobile":
            operation = args.get("operation")
            parameters = args.get("parameters", {})
            if operation in {"mobile_status", "mobile_enable", "mobile_disable", "mobile_pair", "mobile_revoke"} and isinstance(parameters, dict):
                # 本机访问配置不使用任务命令回执；保持参数契约，不附加 command_id。
                self.operations.send(operation, parameters, lambda data: self._data_result("mobile", data, mobileOperation=operation))
        elif action == "pet":
            self.pet_requested.emit()
        elif action == "inline-connection-test":
            if not self._data.get("model_connection", {}).get("configured") or self._settings_feedback.get("busy"):
                return
            def tested(result: dict) -> None:
                ok = result.get("verified") is True
                self.settings_feedback("model", "DeepSeek 连接正常。" if ok else
                                       "连接测试失败，请检查网络、API 密钥和账户余额。", error=not ok)

            if self.operations.send("model_connection_test", {"confirm": True}, tested):
                self.settings_feedback("model", "正在测试 DeepSeek 连接…", busy=True)
        elif action == "inline-connection-save":
            self._save_model_connection(args)
        elif action in {"role-create", "role-switch", "role-rename", "role-delete", "backup", "restore"}:
            self._profile_settings_action(action, args)
        elif action in {"role-dirty", "role-reverted"}:
            self._role_dirty = action == "role-dirty"
        elif action == "save-card":
            self._save_card(args.get("text"))
        elif action == "preference":
            self._set_preference(args)
        elif action == "cleanup":
            self._cleanup()
        elif action == "tool":
            self._tool(args.get("id"))
        elif action in {"workspace-open", "workspace-pick"}:
            self._workspace_action(action)
        elif action == "workspace-edit-save":
            self._save_workspace_edit(args.get("enabled"))
        elif action == "reflection-settings-save":
            self._save_reflection_settings(args)
        elif action in {"plugin-page", "plugin-option", "plugin-command"}:
            self._plugin(action, args)
        elif action in {"plan-chat", "memory-chat", "event"}:
            self._linked_action(action, args)
        elif action in {"activity-source", "activity-message", "activity-adjust", "activity-stop",
                        "pursuit-pause", "pursuit-resume", "pursuit-end"}:
            self._activity_action(action, args.get("id"), args.get("revision"))
        elif action == "asset-pick":
            self._asset_pick(args.get("key"))
        elif action == "pet-slot" and args.get("key") in PET_EXPRESSIONS:
            self._asset_discard()
            self._pet_preview_key = args["key"]
            self._appearance_changed()
        elif action == "asset-reset":
            self._asset_reset(args.get("key"))
        elif action == "asset-save":
            self._asset_save()
        elif action == "asset-discard":
            self._asset_discard()

    def _apply_settings(self, setting: str, operation: str, params: dict, status: str, secret: str = "") -> None:
        if self.lifecycle != "Ready" or self._settings_feedback.get("busy") or not self.confirm_exit():
            return
        self.setting_index = SETTINGS.index(setting)
        self.settings_feedback(setting, status, busy=True)
        self.settings_requested.emit(operation, params, secret)

    def _save_model_connection(self, args: dict[str, Any]) -> None:
        from deskpal.config import deepseek_connection
        from deskpal.credentials import CredentialStoreError, WindowsCredentialStore

        current = self._data.get("model_connection", {})
        revision = current.get("revision")
        secret = args.get("secret")
        if not isinstance(revision, str) or not isinstance(secret, str):
            return
        if current.get("credential_locked"):
            self.settings_feedback("model", "请先移除环境变量中的连接覆盖设置。", error=True)
            return
        try:
            WindowsCredentialStore.validate_secret(secret)
        except CredentialStoreError:
            self.settings_feedback("model", "请输入有效的 DeepSeek API 密钥。", error=True)
            return
        values = dict(deepseek_connection(), credential_mode="system_vault")
        self._apply_settings("model", "setup_save", {"values": values, "expected_revision": revision,
            "credential_action": "replace"}, "正在保存并应用模型连接…", secret)

    def _profile_settings_action(self, action: str, args: dict) -> None:
        profiles = self._data.get("role_profiles", {})
        current = profiles.get("selected_id")
        identity = args.get("id")
        known = any(item.get("id") == identity for item in profiles.get("profiles", []))
        raw_name = args.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if action in {"role-create", "role-rename", "restore"} and (not name or len(name) > 120):
            return
        status = "正在保存角色档案…"
        setting = "role"
        if action == "role-switch" and known and identity != current:
            operation, params, status = "profile_select", {"profile_id": identity, "previous_profile": current}, "正在切换角色…"
        elif action == "role-create":
            operation, params = "profile_create", {"name": name}
        elif action == "role-rename" and known:
            operation, params = "profile_rename", {"profile_id": identity, "name": name}
        elif action == "role-delete" and known and identity != current and args.get("confirmed") == "on":
            operation, params = "profile_delete", {"profile_id": identity}
        elif action == "backup" and current:
            path, _ = QFileDialog.getSaveFileName(self, "导出当前角色备份", "Deskpal-backup.zip", "备份 (*.zip)")
            if not path:
                return
            setting, operation, status = "data", "profile_backup", "正在导出备份…"
            params = {"profile_id": current, "destination": path}
        elif action == "restore":
            path, _ = QFileDialog.getOpenFileName(self, "选择角色备份", "", "备份 (*.zip)")
            if not path:
                return
            setting, operation, status = "data", "profile_restore", "正在恢复角色备份…"
            params = {"name": name, "archive": path}
        else:
            return
        self._apply_settings(setting, operation, params, status)

    def _data_result(self, key: str, value: dict, request: int = 0, **extra: Any) -> None:
        if "_error" not in value:
            if key in {"plugins", "tools"}:
                # QQ 暂不在桌面目录中展示，仍由原有后台配置管理。
                plugin_key = "id" if key == "plugins" else "plugin_id"
                value = {**value, "items": [item for item in value.get("items", []) if item.get(plugin_key) != "qq"]}
            self._data[key] = value
        self.port.publish("data", {"key": key, "value": value, "request": request, **extra})

    def _load(self, args: dict) -> None:
        key = args.get("key")
        if key == "startup":
            self._startup_status()
            return
        if key not in {"plans", "activity", "memory", "tools", "plugins", "role", "settings", "policy", "mobile", "workspace",
                       "reflection", "model_connection", "role_profiles"}:
            return
        if key == "workspace" and self._workspace_saving:
            return
        offset = args.get("offset", 0)
        limit = args.get("limit", 50)
        request = args.get("request", 0)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 50 or type(request) is not int:
            return
        params: dict[str, Any] = {}
        operation = {"plugins": "plugins_catalog", "role": "interaction_snapshot", "settings": "settings", "mobile": "mobile_status",
                     "policy": "notification_policy", "workspace": "workspace_status", "reflection": "reflection_settings",
                     "model_connection": "model_connection_settings", "role_profiles": "role_profiles"}.get(key, "")
        tab = args.get("tab", "")
        if key == "plans":
            if tab == "upcoming":
                operation = "schedule_items"
                params = {"source": "all", "status": "upcoming", "offset": offset, "limit": limit}
            elif tab in {"ongoing", "completed"}:
                operation = "tasks"
                params = {"statuses": ACTIVE_TASKS if tab == "ongoing" else ["Completed"],
                          "arrangements_only": True, "offset": offset, "limit": limit}
            else:
                return
        if key == "activity":
            category = args.get("category", "all")
            if tab not in ("pending", "recent", "topics", "pursuits") or category not in ("all", "chat", "reflection", "review", "work"):
                return
            operation = "proactive_activity"
            params = {"tab": tab, "category": category, "offset": offset, "limit": limit}
        if key == "memory":
            group = {"facts": "facts", "episodes": "episode", "buffer": "buffer"}.get(tab)
            query = args.get("query", "")
            if group is None or not isinstance(query, str) or len(query) > 200:
                return
            operation = "memories"
            params = {"group": group, "query": query, "offset": offset, "limit": limit}
        if key == "tools":
            operation = "tools_catalog"
            group = args.get("group", "all")
            if not isinstance(group, str) or len(group) > 200 or group == "qq":
                return
            previous = self._data.get("tools", {})
            cursors = previous.get("_cursors", {}) if (previous.get("_group"), previous.get("_limit")) == (group, limit) else {}
            cursor = cursors.get(offset) if offset else None
            if offset and cursor is None:
                self._data_result("tools", {"_error": True}, request)
                return
            params = {"plugin_id": group if group != "all" else None, "cursor": cursor, "limit": limit}
        version = self._load_versions.get(key, 0) + 1
        self._load_versions[key] = version

        def done(data: dict[str, Any]) -> None:
            if self._load_versions.get(key) != version:
                return
            if key == "tools" and "_error" not in data:
                next_cursor = data.get("next_cursor")
                data = {**data, "_group": group, "_limit": limit, "_cursors": {**cursors, offset + limit: next_cursor}}
            self._data_result(key, data, request)

        if self.operations.send(operation, params, done) is None:
            self._data_result(key, {"_error": True}, request)

    def _workspace_action(self, action: str) -> None:
        snapshot = self._data.get("workspace", {})
        active = snapshot.get("active_path")
        if not isinstance(active, str) or not active:
            return
        if action == "workspace-open":
            if not Path(active).is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(active)):
                self._toast("无法打开当前工作区文件夹，请检查目录是否可用。")
            return
        if self._workspace_saving or snapshot.get("environment_override") or not isinstance(snapshot.get("revision"), str):
            return
        path = QFileDialog.getExistingDirectory(self, "选择工作区文件夹", snapshot.get("configured_path") or active)
        if not path:
            return

        self._workspace_saving = True
        self._load_versions["workspace"] = self._load_versions.get("workspace", 0) + 1
        self._data_result("workspace", {**snapshot, "saving": True})

        def saved(data: dict[str, Any]) -> None:
            self._workspace_saving = False
            if "_error" in data:
                self._data_result("workspace", snapshot)
                self._load({"key": "workspace"})
                return
            self._data_result("workspace", data)
            self._toast("新目录已保存，重启 Deskpal 后生效。" if data.get("restart_required") else "当前工作区目录已保存。")

        if self.operations.send("workspace_save", {"path": path, "expected_revision": snapshot["revision"]}, saved) is None:
            self._workspace_saving = False
            self._data_result("workspace", snapshot)

    def _save_workspace_edit(self, enabled: Any) -> None:
        snapshot = self._data.get("workspace", {})
        revision = snapshot.get("auto_edit_revision")
        if self._workspace_saving or type(enabled) is not bool or type(revision) is not int:
            return
        self._workspace_saving = True
        self._load_versions["workspace"] = self._load_versions.get("workspace", 0) + 1
        self._data_result("workspace", {**snapshot, "saving": True})

        def saved(data: dict[str, Any]) -> None:
            self._workspace_saving = False
            if "_error" in data:
                self._data_result("workspace", snapshot)
                self._load({"key": "workspace"})
            else:
                self._data_result("workspace", data)
                coordinator = self.chat_coordinator
                for task_id, review in tuple(coordinator.reviews.items()):
                    if review.get("status") in {"Waiting", "NeedsReview"}:
                        coordinator.review(task_id)

        if self.operations.send("workspace_edit_save", {"enabled": enabled, "expected_revision": revision}, saved) is None:
            self._workspace_saving = False
            self._data_result("workspace", snapshot)

    def _save_reflection_settings(self, args: dict[str, Any]) -> None:
        if (set(args) != {"free_enabled", "interval_hours", "daily_limit"} or type(args["free_enabled"]) is not bool
                or type(args["interval_hours"]) is not int or type(args["daily_limit"]) is not int):
            return
        self._load_versions["reflection"] = self._load_versions.get("reflection", 0) + 1

        def saved(data: dict[str, Any]) -> None:
            if "_error" not in data:
                self._data_result("reflection", data, saved=True)
                self._toast("自主思考频率已保存。")
            else:
                self._load({"key": "reflection"})

        self.operations.send("reflection_settings_save", args, saved)

    def _save_card(self, value: Any) -> None:
        snapshot = self._data.get("role", {})
        if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 8192 or "revision" not in snapshot:
            self._toast("请填写不超过约 8 KiB 的角色卡。")
            return

        def done(data: dict) -> None:
            if "_error" not in data:
                self._role_dirty = False
                self._data_result("role", data, saved=True)
                self._toast("角色卡已保存。")

        self.operations.send("interaction_command", {"action": "character_card", "text": value.strip(),
                             "expected_revision": snapshot["revision"]}, done, mutation=True)

    def _set_preference(self, args: dict) -> None:
        key, value = args.get("key"), args.get("value")
        if key == "start_at_login":
            if self.startup_registration is not None and type(value) is bool:
                try:
                    self.startup_registration.set_enabled(value)
                except (ImportError, OSError):
                    self._toast("自启动设置未保存，请检查 Windows 启动文件夹的访问权限后重试。")
                self._startup_status()
            return
        if key in {"quiet_start", "quiet_end", "quiet_enabled", "reminder_bypass"}:
            self._quiet(key, value)
            return
        if key == "density" and value in {"comfortable", "compact"}:
            QSettings().setValue("gui/studio_density", value)
            self._prefs()
        elif key in PREFERENCES:
            if key == "pet_scale":
                if not isinstance(value, (str, int, float)) or type(value) is bool:
                    return
                try:
                    value = float(value) / 100
                except (ValueError, TypeError):
                    return
            if key == "pet_visible" and value is True and not self.preferences.pet_enabled:
                self.preferences.set_pet_enabled(True)
            if not getattr(self.preferences, "set_" + key)(value):
                self._toast("设置未保存，请重试。")
                self._prefs()

    def _startup_status(self) -> None:
        registration = self.startup_registration
        if registration is None:
            self._data_result("startup", {"supported": False})
            return
        try:
            enabled = registration.enabled()
        except (ImportError, OSError):
            self._data_result("startup", {"_error": True})
        else:
            self._data_result("startup", {"supported": True, "enabled": enabled})

    def _quiet(self, key: str, value: Any) -> None:
        existing = self._data.get("policy", {}).get("quiet")
        if not isinstance(existing, dict):
            self._load({"key": "policy"})
            return
        quiet = dict(self._quiet_target or existing)
        if key == "quiet_enabled" and type(value) is bool:
            if value:
                quiet["quiet_start"], quiet["quiet_end"] = self._quiet_last
            else:
                if quiet["quiet_start"] != quiet["quiet_end"]:
                    self._quiet_last = (quiet["quiet_start"], quiet["quiet_end"])
                quiet["quiet_start"] = quiet["quiet_end"]
        elif key == "reminder_bypass" and type(value) is bool:
            quiet[key] = value
        elif key in {"quiet_start", "quiet_end"} and isinstance(value, str):
            try:
                hour, minute = map(int, value.split(":"))
            except ValueError:
                return
            if not 0 <= hour < 24 or not 0 <= minute < 60:
                return
            quiet[key] = hour * 60 + minute
        else:
            return
        self._quiet_target = quiet
        self._send_quiet()

    def _send_quiet(self) -> None:
        if self._quiet_pending or self._quiet_target is None:
            return
        sent = self._quiet_target
        self._quiet_pending = True

        def done(data: dict) -> None:
            self._quiet_pending = False
            if self._quiet_target is sent:
                self._quiet_target = None
                if "_error" not in data:
                    self._data_result("policy", data)
                else:
                    self._load({"key": "policy"})
            else:
                self._send_quiet()

        params: dict[str, Any] = {key: sent[key] for key in ("quiet_start", "quiet_end", "reminder_bypass") if key in sent}
        if self.operations.send("notification_quiet", params, done, mutation=True) is None:
            self._quiet_pending = False
            self._quiet_target = None

    def _cleanup(self) -> None:
        def status(data: dict) -> None:
            if "_error" not in data:
                self._toast("隐私清理已完成。" if data.get("status") == "Completed" else "有清理任务尚未完成。")

        self.operations.send("cleanup_status", {}, status)
        if self.lifecycle == "CleanupBlocked":
            def checked(_: dict[str, Any]) -> None:
                self.operations.send("cleanup_status", {}, status)
            self.operations.send("retry_cleanup", {}, checked)

    def _tool(self, identity: Any) -> None:
        catalog = self._data.get("tools", {})
        if any(item.get("id") == identity for item in catalog.get("items", [])):
            self.operations.send("tool_detail", {"id": identity, "catalog_revision": catalog.get("catalog_revision")},
                                 lambda data: self.port.publish("tool", data) if "_error" not in data else None)

    def _plugin(self, action: str, args: dict) -> None:
        identity = args.get("id")
        if not any(item.get("id") == identity and item.get("page_title") for item in self._data.get("plugins", {}).get("items", [])):
            return

        def load() -> None:
            self.operations.send("plugin_page", {"plugin_id": identity},
                                 lambda data: self.port.publish("plugin", data))

        if action == "plugin-page":
            load()
        elif action == 'plugin-command' and isinstance(args.get('parameters'), dict):
            self.operations.send('plugin_command', {'plugin_id': identity, 'action': args.get('operation'),
                'parameters': args['parameters']}, lambda data: self.port.publish('plugin', data))
        elif type(args.get("value")) is bool and type(args.get("revision")) is int:
            self.operations.send("plugin_set_option", {"plugin_id": identity, "key": args.get("key"),
                                 "value": args["value"], "expected_revision": args["revision"]}, lambda _: load())

    def _linked_action(self, action: str, args: dict) -> None:
        identity = args.get("id")
        if not isinstance(identity, str):
            return
        if action == "memory-chat":
            item: dict[str, Any] | None = next((row for row in self._data.get("memory", {}).get("items", []) if row.get("id") == identity), {})
            source = (item or {}).get("source", {})
            if source.get("session_id"):
                self.open_conversation(source["session_id"], source.get("task_id"))
        elif action == "event":
            item = next((row for task in self._visible_tasks() for row in scheduled_from_review(
                self.chat_coordinator.reviews.get(task, {})) if row.get("id") == identity), None)
            if item:
                self.port.publish("schedule-detail", item)
        else:
            item = next((row for row in self._data.get("plans", {}).get("items", []) if row.get("id") == identity), None)
            if item is None:
                return
            if args.get("tab") == "upcoming":
                target = self.identity or self.chat_coordinator.default_id
                if target:
                    existing = self.chat_coordinator.draft(target).text
                    title = item.get("title") or item.get("label") or "这项安排"
                    text = f"我想调整「{title}」："
                    if self.chat_coordinator.edit_draft(target, (existing + "\n" if existing else "") + text):
                        self.open_conversation(target)
            else:
                self.navigate("task", identity)

    def _activity_action(self, action: str, identity: Any, revision: int | None = None) -> None:
        if not isinstance(identity, str):
            return
        item = next((row for row in self._data.get("activity", {}).get("items", []) if row.get("id") == identity), None)
        if item is None:
            return
        if action.startswith("pursuit-"):
            if item.get("category") != "pursuit" or revision != item.get("revision"):
                self._toast("目标已变化，请刷新后重试。")
                return
            status = {"pursuit-pause":"paused", "pursuit-resume":"active", "pursuit-end":"abandoned"}[action]

            def changed(data: dict) -> None:
                if "_error" not in data:
                    self._toast({"paused":"已暂停自主目标。", "active":"已恢复目标并安排后续行动。",
                                 "abandoned":"已结束目标，已有作品保留。"}[status])
                self.port.publish("activity-changed", {})

            self.operations.send("character_goal_control", {"id":identity,"revision":revision,"status":status},
                                 changed, mutation=True)
        elif action in {"activity-source", "activity-message"}:
            link = item.get("source" if action == "activity-source" else "message")
            if link and link.get("conversation_id"):
                self.open_conversation(link["conversation_id"], link.get("task_id"))
        elif action == "activity-stop":
            expected = item.get("stop_status")
            if expected in {"pending", "running", "blocked"} and item.get("attention_id"):
                def stopped(data: dict) -> None:
                    if "_error" not in data:
                        self._toast("已停止续办，已完成的操作保留。" if item.get("category") == "work" else "已停止周期跟进。")
                    self.port.publish("activity-changed", {})

                self.operations.send("attention_end", {"id": item["attention_id"], "expected_status": expected},
                    stopped, mutation=True)
        elif item.get("adjustable"):
            target = self.chat_coordinator.default_id
            if target:
                current = self.chat_coordinator.draft(target).text
                title = " ".join(item["title"].split())[:160]
                draft = f"关于「{title}」，我想调整接下来的关注："
                if self.chat_coordinator.edit_draft(target, current + "\n" + draft if current else draft):
                    self.open_conversation(target)

    def _appearance_changed(self) -> None:
        profiles = self.chat_coordinator.appearance.profiles
        self._data_result("appearance", {key: profiles.get(slot, {}) for key, slot in SLOTS.items()})
        key = self._pet_preview_key
        asset = profiles.get(SLOTS[key], {}).get("effective_asset_id")
        if asset:
            self._pet_preview_id = self._image_request({"asset_id": asset}, self._asset_generation)
        else:
            self._pet_preview_id = None
            pixmap = QPixmap()
            try:
                raw = resources.files("deskpal.gui").joinpath("assets", "pet", PET_EXPRESSIONS[key] + ".png").read_bytes()
                pixmap.loadFromData(raw, "PNG")
            except OSError:
                pass
            self.port.publish("image", {"key": key, "url": pixmap_url(pixmap.scaled(
                320, 320, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)) if not pixmap.isNull() else ""})

    def _image_request(self, params: dict, generation: int) -> str | None:
        try:
            return self.bridge.send_image("asset_preview", {**params, "max_edge": 320}, generation)
        except (ValueError, RuntimeError, BufferError):
            self._toast("图片通道暂不可用，请重试。")
            return None

    def _asset_pick(self, key: Any) -> None:
        if key not in SLOTS:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择图片", "", "图片 (*.png *.jpg *.jpeg)")
        if not path:
            return
        self._asset_discard()
        generation = self._asset_generation
        slot = SLOTS[key]

        def done(data: dict) -> None:
            token = data.get("token")
            if not token:
                return
            if self._asset_generation != generation:
                self.operations.send("asset_import_discard", {"token": token})
                return
            self._asset_pending = {"token": token, "slot": slot, "generation": generation,
                                   "display_mode": "contain" if slot.startswith("pet_") else "circle",
                                   "crop": [0, 0, 1, 1]}
            self._asset_image = self._image_request({"token": token}, generation)

        self.operations.send("asset_import_prepare", {"path": path, "slot": slot, "generation": generation}, done)

    def _asset_reply(self, envelope: dict) -> None:
        if envelope.get("privacy_epoch") != self.bridge.privacy_epoch:
            return
        identity = envelope.get("request_id")
        if identity not in (self._pet_preview_id, self._asset_image):
            return
        data = envelope.get("image", {}).get("png")
        if not envelope.get("ok") or not isinstance(data, bytes):
            self._toast("无法预览图片。")
            if identity == self._asset_image:
                self._asset_discard()
            return
        if identity == self._pet_preview_id:
            self.port.publish("image", {"key": self._pet_preview_key, "url": png_url(data)})
        elif envelope.get("generation") == self._asset_generation:
            self.port.publish("asset-preview", {"url": png_url(data)})

    def _asset_save(self) -> None:
        pending = self._asset_pending
        profile = self.chat_coordinator.appearance.profiles.get(pending.get("slot", ""), {})
        if not pending or "revision" not in profile:
            return

        def done(data: dict) -> None:
            if "_error" not in data:
                if self._asset_pending is pending:
                    self._asset_pending = {}
                self.chat_coordinator.appearance.refresh()
                self._toast("图片已保存。")

        if self.operations.send("appearance_apply", {**pending, "expected_revision": profile["revision"]}, done) is None:
            self._toast("图片保存尚未受理。请重新选择图片再试。")
            self._asset_discard()

    def _asset_reset(self, key: Any) -> None:
        slot = SLOTS.get(key)
        profile = self.chat_coordinator.appearance.profiles.get(slot or "", {})
        if "revision" in profile:
            self.operations.send("appearance_reset", {"slot": slot, "expected_revision": profile["revision"]},
                                 lambda _: self.chat_coordinator.appearance.refresh())

    def _asset_discard(self) -> None:
        pending = self._asset_pending
        self._asset_pending = {}
        self._asset_image = None
        self._asset_generation += 1
        if pending:
            self.operations.send("asset_import_discard", {"token": pending["token"]})


class StudioPetChat(StudioChatSurface):
    def __init__(self, coordinator: ChatCoordinator) -> None:
        super().__init__(coordinator, "pet")
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("Deskpal · 聊天")
        self.resize(410, 520)
        self.anchor: QWidget | None = None
        self._disposing = False
        self.load_studio()

    def open_for(self, anchor: QWidget) -> None:
        self.anchor = anchor
        self._select(self.chat_coordinator.default_id)
        self.reanchor()
        self.show()
        self.raise_()
        self.activateWindow()
        self.view.setFocus()
        self.port.focusInput.emit()

    def reanchor(self) -> None:
        if self.anchor is None:
            return
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QApplication

        area = self.anchor.screen().availableGeometry()
        self.resize(min(410, area.width()), min(520, area.height()))
        frame = self.anchor.frameGeometry()
        x = frame.right() + 12
        if x + self.width() > area.right():
            x = frame.left() - self.width() - 12
        pos = QPoint(x, frame.center().y() - self.height() // 2)
        self.move(clamp_position(pos, (self.width(), self.height()),
                                 [screen.availableGeometry() for screen in QApplication.screens()]))

    def changeEvent(self, event: Any) -> None:
        from PySide6.QtCore import QEvent

        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow() and self.isVisible():
            QTimer.singleShot(0, self, self._hide_if_inactive)

    def _hide_if_inactive(self) -> None:
        if not self._choosing_file and not self.isActiveWindow():
            self.hide()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._disposing:
            self.attached = False
            self.release_studio()
            event.accept()
        else:
            event.ignore()
            self.hide()

    def dispose(self) -> None:
        self._disposing = True
        self.close()
        self.deleteLater()
