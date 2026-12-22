"""会话、草稿与聊天回执。主窗口与桌宠窗口共享一个协调器。"""
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal

from .appearance import AppearanceController
from .channel import Channel


MAX_REVIEWS = 128
MAX_DRAFTS = 128
MAX_DRAFT_BYTES = 512 * 1024

@dataclass
class Draft:
    text: str = ""
    revision: int = 0


class ChatCoordinator(QObject):
    conversations_changed = Signal()
    timeline_changed = Signal(str)
    task_changed = Signal(str)
    reviews_cleared = Signal()
    tool_results_requested = Signal(str)
    draft_changed = Signal(str, str, int)
    notice = Signal(str)
    ready_changed = Signal()
    expand_requested = Signal(str, str)
    appearance_changed = Signal()
    message_accepted = Signal(str, str, int)
    flush_requested = Signal()

    def __init__(self, bridge: Any, parent: QObject | None = None, *, preferences: Any = None) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.preferences = preferences
        self.channel = Channel(bridge, self)
        self.channel.notice.connect(self.notice)
        self.appearance = AppearanceController(bridge, self)
        self.conversations: dict[str, dict[str, Any]] = {}
        self.timelines: dict[str, list[dict[str, Any]]] = {}
        self.cursors: dict[str, Any] = {}
        self.more: dict[str, bool] = {}
        self.accepted: dict[str, tuple[int, str]] = {}
        from .uploads import UploadDrafts
        self.uploads = UploadDrafts(self)
        self.uploads.changed.connect(self.timeline_changed)
        self.uploads.notice.connect(self.notice)
        self.drafts: dict[str, Draft] = {}
        self._draft_revision = 0
        self.reviews: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.grants: dict[str, set[str]] = {}
        self.task_pending: set[str] = set()
        self.submissions: dict[str, dict[str, Any]] = {}
        self.task_commands: dict[str, dict[str, Any]] = {}
        self.cleanup_jobs: set[str] = set()
        self._views: dict[int, str] = {}
        self._review_views: dict[int, str] = {}
        self._reads: set[str] = set()
        self._review_queue: OrderedDict[str, None] = OrderedDict()
        self._capacity_noticed_at = -10.0
        self.default_id = ""
        self.model_ready = False
        self.available = False
        self.directory_cursor: Any = None
        self.directory_more = False
        self.archived = False
        self.timer = QTimer(self); self.timer.setInterval(1800); self.timer.timeout.connect(self.poll)
        bridge.state_changed.connect(self.set_state)
        if hasattr(bridge, "privacy_changed"):
            bridge.privacy_changed.connect(self.clear_sensitive)
        self.set_state(str(getattr(bridge, "state", "Initializing")))

    def set_state(self, state: str) -> None:
        self.available = state == "Ready"
        if self.available:
            self.timer.start(); self.refresh_directory(); self.read_settings()
        else:
            self.timer.stop()
            if state in {"Closing", "Closed", "StartupFailed"}: self.clear_sensitive()
        self.ready_changed.emit()

    def _read(self, key: str, op: str, params: dict[str, Any], callback: Any, on_error: Any = None) -> None:
        if not self.available or key in self._reads:
            return
        self._reads.add(key)
        def done(data: dict[str, Any]) -> None:
            self._reads.discard(key)
            if "_error" not in data:
                callback(data)
            elif on_error is not None:
                on_error(data)
        if self.channel.send(op, params, done) is None:
            self._reads.discard(key)
            if on_error is not None: on_error({"_error": {"message": "审核读取暂未受理，请稍后重新读取。"}})

    def read_settings(self) -> None:
        def done(data: dict[str, Any]) -> None:
            self.model_ready = bool(data.get("llm_ready", False)); self.ready_changed.emit()
        self._read("settings", "settings", {}, done)

    def refresh_directory(self, more: bool = False) -> None:
        if not self.default_id:
            self._read("default", "conversation_ensure_default", {}, self._default)
        archived = self.archived

        def done(data: dict[str, Any]) -> None:
            if self.archived == archived:
                self._directory(data, more)
            else:
                self.refresh_directory()

        self._read("directory", "conversation_list", {"cursor": self.directory_cursor if more else None, "limit": 100,
                   "archived": archived}, done)

    def _default(self, data: dict[str, Any]) -> None:
        value = data.get("conversation", data)
        self.default_id = str(value.get("id", value.get("conversation_id", "")))
        if self.default_id:
            self.conversations[self.default_id] = value
        self.conversations_changed.emit()

    def _directory(self, data: dict[str, Any], more: bool) -> None:
        if not more:
            visible = {self.default_id, *self._views.values()}
            self.conversations = {key: value for key, value in self.conversations.items() if key in visible}
        for item in data.get("items", []):
            identity = str(item.get("id", item.get("conversation_id", "")))
            if identity:
                self.conversations[identity] = item
        self.directory_cursor, self.directory_more = data.get("next_cursor"), bool(data.get("has_more"))
        self.conversations_changed.emit()

    def create(self, title: str) -> None:
        def done(data: dict[str, Any]) -> None:
            if "_error" in data:
                return
            value = data.get("conversation", data); identity = str(value.get("id", value.get("conversation_id", "")))
            if identity:
                self.conversations[identity] = value
            self.conversations_changed.emit(); self.expand_requested.emit(identity, "")
        self.channel.send("conversation_create", {"title": title}, done, mutation=True)

    def update_conversation(self, identity: str, **changes: Any) -> None:
        item = self.conversations.get(identity)
        if item:
            def done(data: dict[str, Any]) -> None:
                if data.get("id") == identity and "_error" not in data:
                    self.conversations[identity] = data
                    self.conversations_changed.emit()
                self.refresh_directory()

            self.channel.send("conversation_update", {"id": identity, "expected_revision": item["revision"], **changes}, done, mutation=True)

    def remove_conversation(self, identity: str, delete: bool = False) -> None:
        item = self.conversations.get(identity)
        if item:
            def done(data: dict[str, Any]) -> None:
                if delete and "_error" not in data:
                    self.conversations.pop(identity, None)
                self._cleanup_receipt(data)

            self.channel.send("conversation_delete" if delete else "conversation_clear", {"id": identity, "expected_revision": item["revision"]}, done, mutation=True)

    def _cleanup_receipt(self, data: dict[str, Any]) -> None:
        if "_error" in data: return
        job_id = str(data.get("job_id", "")); status = data.get("status")
        if job_id:
            if status == "Pending": self.cleanup_jobs.add(job_id)
            else: self.cleanup_jobs.discard(job_id)
        self.notice.emit(("正文已遮蔽，正在等待运行中的工作结束。" if status == "Pending" else "会话清理已完成。") + f" 影响任务 {data.get('affected_task_count', 0)} 项；聊天、依赖任务正文及关联提醒已纳入清理，独立长期记忆保留。")
        self.refresh_directory()

    def watch(self, view: QObject, identity: str, visible: bool) -> None:
        if visible and identity:
            self._views[id(view)] = identity; self.load(identity)
        else:
            self._views.pop(id(view), None)

    def draft(self, identity: str) -> Draft:
        hot = set(self._views.values()) | {item["conversation_id"] for item in self.submissions.values()} | {identity}
        for key in tuple(self.drafts):
            if not self.drafts[key].text and key not in hot and len(self.drafts) >= MAX_DRAFTS:
                self.drafts.pop(key)
        if identity not in self.drafts and len(self.drafts) < MAX_DRAFTS: self.drafts[identity] = Draft(revision=self._draft_revision)
        return self.drafts.get(identity, Draft())

    def edit_draft(self, identity: str, text: str) -> bool:
        if not self.available:
            self.notice.emit("后台尚未就绪，暂不能编辑聊天草稿。")
            return False
        draft = self.draft(identity)
        if len(text) > 20000 or len(text.encode("utf-8")) > 64000:
            self.notice.emit("这份草稿过长（最多 20,000 字符 / 64,000 字节）；新输入未保存，原草稿已保留。")
            self.draft_changed.emit(identity, draft.text, draft.revision); return False
        total = sum(len(item.text.encode("utf-8")) for key, item in self.drafts.items() if key != identity)
        if text and (total + len(text.encode("utf-8")) > MAX_DRAFT_BYTES or identity not in self.drafts):
            self.notice.emit("草稿总容量已满（最多 128 份 / 512 KiB）；新输入未保存，请先发送或清除已有草稿。")
            self.draft_changed.emit(identity, draft.text, draft.revision)
            return False
        if identity not in self.drafts: return True
        if draft.text != text:
            self._draft_revision += 1
            draft.text = text
            draft.revision = self._draft_revision
            self.draft_changed.emit(identity, text, draft.revision)
        return True

    def load(self, identity: str, older: bool = False) -> None:
        if not identity:
            return
        params: dict[str, Any] = {"id": identity, "limit": 50}
        self._read("timeline:" + identity, "conversation_timeline", params, lambda data: self._timeline(identity, data, False))

    def _timeline(self, identity: str, data: dict[str, Any], older: bool) -> None:
        conversation = data.get("conversation", {})
        incoming = data.get("items", [])
        merged = {str(item.get("id")): item for item in incoming}
        ordered = sorted(merged.values(), key=lambda item: item.get("sequence", 0))
        cursor, more = data.get("next_cursor"), bool(data.get("has_more"))
        # 轮询仍然发现新消息和任务版本；内容不变时不构造窗口快照。
        if (self.timelines.get(identity) == ordered and self.cursors.get(identity) == cursor
                and self.more.get(identity) == more
                and (not conversation or self.conversations.get(identity) == conversation)):
            return
        if conversation:
            self.conversations[identity] = conversation
        for item in ordered:
            if item.get("kind") == "task_card" and item.get("visible", True):
                self.review(str(item.get("task_id", "")))
        self.timelines.pop(identity, None)
        self.timelines[identity] = ordered
        for cached in tuple(self.timelines):
            if len(self.timelines) <= 4: break
            if cached not in set(self._views.values()) and cached != identity:
                self.timelines.pop(cached, None); self.cursors.pop(cached, None); self.more.pop(cached, None)
        self.cursors[identity], self.more[identity] = cursor, more
        self.timeline_changed.emit(identity)

    def latest(self, identity: str) -> None:
        self.load(identity)

    def read_page(self, identity: str, before: int, callback: Any, key: str) -> None:
        self._read(key, "conversation_timeline", {"id": identity, "before": before, "limit": 50}, callback, callback)

    def locate(self, identity: str, task_id: str, callback: Any, key: str) -> None:
        self._read(key, "conversation_task_location", {"id": identity, "task_id": task_id}, callback, callback)

    def load_body(self, identity: str, item_id: str, offset: int = 0) -> None:
        def done(data: dict[str, Any]) -> None:
            value = data.get("item", data)
            body = str(value.get("body", ""))
            for item in self.timelines.get(identity, []):
                if item.get("id") == item_id:
                    item["body"] = body
                    item["body_start"] = offset
                    item["body_truncated"] = bool(data.get("has_more", value.get("has_more", False)))
                    item["body_offset"] = data.get("next_offset", offset + len(body))
            self.timeline_changed.emit(identity)
        self._read("body:" + item_id, "conversation_item", {"id": identity, "item_id": item_id, "offset": offset, "limit": 32768}, done)

    def submit(self, identity: str, *, target_task: str = '', target_revision: int | None = None) -> None:
        if not self.available:
            self.notice.emit("后台尚未就绪，暂不能发送消息。")
            return
        draft = self.draft(identity)
        conversation = self.conversations.get(identity, {})
        if conversation.get("archived_at") or conversation.get("archived"):
            self.notice.emit("这段会话已归档，恢复后可以继续聊天；草稿已保留。"); return
        if len(self.submissions) >= 32:
            self.notice.emit("正在核对多条消息回执，请等当前请求处理后再发送。"); return
        if identity in self.uploads.busy:
            self.notice.emit("正在读取附件，请稍后发送。")
            return
        files = self.uploads.files.get(identity, ())
        message = draft.text if draft.text.strip() else "请阅读并概括这些附件。" if files else ""
        if not self.model_ready or not message:
            self.notice.emit("请先在设置中完成模型连接，再发送消息。" if not self.model_ready else "请写下要说的话。")
            return
        if len(draft.text) > 20000 or len(draft.text.encode("utf-8")) > 64000:
            self.notice.emit("这条消息过长，请拆分后发送（最多 20,000 字符 / 64,000 字节）。"); return
        if any(item["conversation_id"] == identity and item["draft_revision"] == draft.revision for item in self.submissions.values()):
            self.notice.emit("这份草稿已提交，正在核对回执，请勿重复发送。"); return
        if "context_epoch" not in conversation and "epoch" not in conversation:
            self.load(identity); self.notice.emit("正在读取会话版本，请稍后发送。"); return
        command = str(uuid4())
        record: dict[str, Any] = {"command_id": command, "conversation_id": identity, "draft_revision": draft.revision, "request": message, "at": monotonic(), "state": "正在发送"}
        self.submissions[command] = record
        record["parameters"] = {"request": message, "conversation_id": identity, "expected_context_epoch": conversation.get("context_epoch", conversation.get("epoch")), "command_id": command}
        record['operation'] = 'task_answer' if target_task else 'submit'
        if target_task:
            if len(draft.text.encode('utf-8')) > 8192:
                self.submissions.pop(command, None)
                self.notice.emit('补充回答最多 8 KiB，请拆分后发送。'); return
            record['parameters'] = dict(task_id=target_task, content=message, command_id=command,
                conversation_id=identity, expected_context_epoch=conversation.get('context_epoch', conversation.get('epoch')),
                expected_revision=target_revision)
        if files:
            record["parameters"]["uploads"] = files
            record["uploads"] = [f.meta() for f in files]
            record["original_text"] = draft.text
        receipt = self.channel.send(record["operation"], record["parameters"], lambda data: self._submitted(command, data))
        if receipt is None:
            self.submissions.pop(command, None)
            self.notice.emit("未能提交，原文已保留在输入框。")
            return
        # 此后原文归待受理记录所有。迟到的回执不能清空下一份草稿。
        if files:
            self.uploads.set(identity, ())
            if not draft.text:
                self._draft_revision += 1
                draft.revision = self._draft_revision
                self.draft_changed.emit(identity, "", draft.revision)
        self.edit_draft(identity, "")
        self.timeline_changed.emit(identity)

    def _return_submission(self, command: str, reason: str) -> None:
        item = self.submissions[command]
        identity = item["conversation_id"]
        # 先让两个窗口交出尚在防抖期的文字，避免直接覆盖下一句。
        self.flush_requested.emit()
        draft = self.draft(identity)
        if (not draft.text and identity not in self.uploads.files and identity not in self.uploads.busy
                and self.edit_draft(identity, item.get("original_text", item["request"]))):
            self.uploads.set(identity, item["parameters"].get("uploads", ()))
            self.submissions.pop(command)
        else:
            item.update(returned=True, retryable=False, state="未受理，原文已保留")
        self.timeline_changed.emit(identity)
        self.notice.emit(reason)
        self.load(identity)

    def recover_submission(self, command: str) -> None:
        item = self.submissions.get(command)
        if not item or not item.get("returned"):
            return
        self.flush_requested.emit()
        identity = item["conversation_id"]
        text = self.draft(identity).text
        files = item["parameters"].get("uploads", ())
        if files and (identity in self.uploads.files or identity in self.uploads.busy):
            self.notice.emit("请先处理当前附件，再取回上条消息。")
            return
        if self.edit_draft(identity, item.get("original_text", item["request"]) + ("\n" + text if text else "")):
            if files:
                self.uploads.set(identity, files)
            self.submissions.pop(command)
            self.timeline_changed.emit(identity)

    def retry_submission(self, command: str) -> None:
        record = self.submissions.get(command)
        if record and record.get("retryable"):
            conversation = self.conversations.get(record["conversation_id"], {})
            if conversation.get("archived_at") or conversation.get("archived"):
                self.notice.emit("这段会话已归档，恢复后可以重试；原消息与命令已保留。"); return
            record["retryable"] = False; record["at"] = monotonic(); record["state"] = "使用原命令重试受理"
            self.channel.send(record.get('operation', 'submit'), record["parameters"], lambda data: self._submitted(command, data))
            self.timeline_changed.emit(record["conversation_id"])
        else:
            self.poll()

    def _submitted(self, command: str, data: dict[str, Any]) -> None:
        item = self.submissions.get(command)
        if item is None:
            return
        identity = item["conversation_id"]
        if "_error" in data:
            if data['_error'].get('code') in {'Blocked', 'Conflict', 'NotFound', 'Rejected'}:
                self._return_submission(command, str(data["_error"].get("message") or "任务状态已变化，原文已保留。"))
                return
            item["state"] = "受理结果未确认，正在核查"; item["at"] = 0
            self.timeline_changed.emit(identity); return
        if data.get("accepted") is False:
            self._return_submission(command, str(data.get("reason") or "消息未受理，原文已保留。"))
            return
        if data.get("accepted") or data.get("task_id"):
            self.submissions.pop(command, None); self.load(identity)
            self.message_accepted.emit(identity, str(item['parameters'].get('task_id', '')),
                                       int(item['parameters'].get('expected_revision') or 0))
            self.notice.emit("")
            if data.get("task_id"):
                self.review(str(data["task_id"]))
        self.timeline_changed.emit(identity)

    def review(self, task_id: str) -> None:
        if task_id:
            self._enqueue_review(task_id); self._drain_reviews()

    def _review_pins(self) -> set[str]:
        return (set(self._review_views.values()) | set(self.task_commands) | self.task_pending
                | {identity for identity, grants in self.grants.items() if grants}
                | {str(item["task_id"]) for identity in set(self._views.values())
                   for item in self.timelines.get(identity, []) if item.get("task_id") and item.get("visible", True)})

    def _capacity_notice(self) -> None:
        if monotonic() - self._capacity_noticed_at >= 8:
            self._capacity_noticed_at = monotonic()
            self.notice.emit("审核缓存已满（最多 128 项），请先处理已选授权或关闭其他审核内容，再重新读取；现有选择已保留。")

    def _reserve_review(self, task_id: str) -> bool:
        if task_id in self.reviews:
            self.reviews.move_to_end(task_id); return True
        pins = self._review_pins()
        while len(self.reviews) >= MAX_REVIEWS:
            candidate = next((identity for identity in self.reviews if identity not in pins), None)
            if candidate is None:
                self._capacity_notice(); return False
            self.reviews.pop(candidate); self.grants.pop(candidate, None); self.accepted.pop(candidate, None)
        return True

    def _enqueue_review(self, task_id: str) -> None:
        if task_id in self.reviews: self.reviews.move_to_end(task_id)
        if "task:" + task_id in self._reads or task_id in self._review_queue: return
        if len(self._review_queue) >= MAX_REVIEWS or (task_id not in self.reviews and len(self.reviews) >= MAX_REVIEWS and not (set(self.reviews) - self._review_pins())):
            self._capacity_notice(); return
        self._review_queue[task_id] = None

    def watch_review(self, token: int, task_id: str | None) -> None:
        if task_id: self._review_views[token] = task_id
        else: self._review_views.pop(token, None)

    def _drain_reviews(self) -> None:
        active = sum(key.startswith("task:") for key in self._reads)
        while self._review_queue and active < 4 and len(self.channel.pending) < 10 and self.available:
            task_id, _ = self._review_queue.popitem(last=False)
            if "task:" + task_id in self._reads: continue
            active += 1
            self._read("task:" + task_id, "task_review", {"task_id": task_id}, lambda value, task_id=task_id: self.set_review(task_id, value), lambda data, task_id=task_id: self._review_failed(task_id, data))

    def _review_failed(self, task_id: str, data: dict[str, Any]) -> None:
        if not self._reserve_review(task_id): return
        value = dict(self.reviews.get(task_id, {})); value["review_unavailable"] = str(data.get("_error", {}).get("message", "当前审核不可用，请重新读取。")); value["available_actions"] = []
        self.reviews[task_id] = value; self.task_changed.emit(task_id); self._drain_reviews()

    def set_review(self, task_id: str, value: dict[str, Any]) -> None:
        before = self.reviews.get(task_id, {})
        if int(value.get("task_revision", 0)) < int(before.get("task_revision", 0)):
            return
        if int(value.get("confirmation_revision", 0)) < int(before.get("confirmation_revision", 0)):
            return
        if not self._reserve_review(task_id): return
        accepted = self.accepted.get(task_id)
        if (accepted and value.get("confirmation_state") != "accepted"
                and int(value.get("confirmation_revision", 0)) > int(before.get("confirmation_revision", 0))):
            # A newer dispatcher snapshot can finish or reject an accepted
            # confirmation even without changing the plan itself.
            self.accepted.pop(task_id, None); accepted = None
        if accepted and value.get("task_revision") == accepted[0] and value.get("plan_hash") == accepted[1] and value.get("confirmation_state") != "accepted":
            value = dict(value); value["confirmation_state"] = "accepted"; value["available_actions"] = [action for action in value.get("available_actions", []) if action != "confirm"]
        if value.get("confirmation_state") == "accepted":
            self.accepted[task_id] = (int(value.get("task_revision", 0)), str(value.get("plan_hash", "")))
        if before.get("task_revision") != value.get("task_revision") or before.get("plan_hash") != value.get("plan_hash"):
            self.grants.pop(task_id, None)
        self.reviews[task_id] = value; self.task_changed.emit(task_id); self._drain_reviews()
        record = self.task_commands.get(task_id)
        if record and record["action"] == "cancel" and (value.get("status") == "Cancelled" or value.get("task", {}).get("cancel_requested")):
            # 兼容旧后台已取消却未保存回执的情况，以实际任务状态结束核查。
            self._task_receipt(task_id, {"accepted": True, "task_id": task_id, "status": value.get("status")})
        if before.get("confirmation_state") == "accepted" and value.get("confirmation_state") != "accepted":
            self.notice.emit(str(value.get("blocked_reason") or {
                "Completed": "操作已完成。", "Failed": "操作未完成，请查看执行记录。",
                "NeedsReview": "操作未能继续，请查看当前任务说明。",
                "Running": "正在执行已确认的操作。"}.get(str(value.get("status")), "任务状态已更新。")))

    def set_grant(self, task_id: str, tool: str, enabled: bool) -> None:
        if task_id not in self.reviews: return
        grant = self.grants.setdefault(task_id, set())
        grant.add(tool) if enabled else grant.discard(tool)
        self.task_changed.emit(task_id)

    def confirm(self, task_id: str) -> None:
        review = self.reviews.get(task_id, {})
        if (not review or task_id in self.task_pending or "confirm" not in review.get("available_actions", [])
                or review.get("confirmation_state") == "accepted"
                or not set(review.get("missing_permissions", {}).get("high_risk_tools", [])).issubset(self.grants.get(task_id, set()))):
            return
        self._task_send(task_id, "confirm", {"task_id": task_id, "plan_hash": review.get("plan_hash"), "expected_revision": review.get("task_revision"), "ordinary_tools": list(review.get("missing_permissions", {}).get("ordinary_tools", [])), "high_risk_tools": sorted(self.grants.get(task_id, set()))})

    def task_action(self, task_id: str, action: str) -> None:
        if task_id not in self.task_pending:
            params: dict[str, Any] = {"task_id": task_id}
            if action == "reject_tools":
                review = self.reviews.get(task_id, {})
                if action not in review.get("available_actions", []):
                    return
                params.update(plan_hash=review.get("plan_hash"), expected_revision=review.get("task_revision"))
            self._task_send(task_id, action, params)

    def review_uncertain(self, task_id: str, verdict: str, evidence: str) -> None:
        self._task_send(task_id, "review_uncertain", {"task_id": task_id, "verdict": verdict, "evidence": evidence})

    def _task_send(self, task_id: str, action: str, params: dict[str, Any]) -> None:
        previous = self.task_commands.get(task_id)
        if previous is None and len(self.task_commands) >= 32:
            self.notice.emit("正在核对多项操作回执，请等待当前结果后再继续。"); return
        if previous and (previous["action"] != action or previous["parameters"] != params):
            self.notice.emit("上一项操作回执尚未核实，请先核查结果。"); return
        if previous and not previous.get("retryable"):
            self.reconcile_task(task_id); return
        record = previous or {"command_id": str(uuid4()), "action": action, "parameters": params, "at": monotonic()}
        record["retryable"] = False; record["at"] = monotonic(); self.task_commands[task_id] = record
        self.task_pending.add(task_id); self.task_changed.emit(task_id)
        command_id = record["command_id"]
        if self.channel.send(action, {**params, "command_id": command_id},
                             lambda data: self._task_receipt(task_id, data, command_id=command_id)) is None:
            record["at"] = 0

    def _task_receipt(self, task_id: str, data: dict[str, Any], *, command_id: str | None = None) -> None:
        record = self.task_commands.get(task_id)
        if not record or (command_id is not None and record["command_id"] != command_id): return
        if "_error" in data:
            record["error"] = data["_error"]
            record["at"] = 0; self.notice.emit("操作返回错误，正在核查是否已受理。"); return
        if data.get("accepted") or data.get("task_id") == task_id:
            self.task_pending.discard(task_id)
            if record["action"] == "confirm":
                review = self.reviews.get(task_id, {})
                self.accepted[task_id] = (int(review.get("task_revision", 0)), str(review.get("plan_hash", "")))
                review["confirmation_state"] = "accepted"
                review["available_actions"] = [item for item in review.get("available_actions", []) if item != "confirm"]
            self.task_commands.pop(task_id, None); self.review(task_id); self.task_changed.emit(task_id)
            self.notice.emit("取消请求已受理；已完成的操作不会自动撤销。" if record["action"] == "cancel" else
                             "已拒绝本轮操作，正在继续处理你的请求。" if record["action"] == "reject_tools" else
                             "已记录核实结果。" if record["action"] == "review_uncertain" else
                             "操作已受理，正在更新状态。")
        else:
            record["at"] = 0
            self.notice.emit("尚未取得明确受理回执，正在核查操作状态。")

    def reconcile_task(self, task_id: str) -> None:
        record = self.task_commands.get(task_id)
        if not record: return
        record["at"] = monotonic()
        def done(data: dict[str, Any]) -> None:
            if self.task_commands.get(task_id) is not record:
                return
            if data.get("accepted"):
                self._task_receipt(task_id, data)
            elif data.get("known") is False:
                if record.get("error"):
                    self.task_commands.pop(task_id, None); self.task_pending.discard(task_id)
                    self.accepted.pop(task_id, None); self.review(task_id); self.task_changed.emit(task_id)
                    self.notice.emit(str(record["error"].get("message") or "操作未受理，请查看任务说明。"))
                    return
                first_unknown = not record.get("retryable")
                record["retryable"] = True; self.task_pending.discard(task_id); self.task_changed.emit(task_id)
                if first_unknown:
                    self.notice.emit("后台尚无此命令回执，可点击原操作使用相同命令重试。")
                if record["action"] == "cancel":
                    self.review(task_id)
        self._read("task-receipt:" + task_id, "command_status", {"command_id": record["command_id"]}, done)

    def poll(self) -> None:
        for job_id in tuple(self.cleanup_jobs):
            self._read("cleanup:" + job_id, "conversation_cleanup_status", {"job_id": job_id}, self._cleanup_receipt)
        for task_id, record in tuple(self.task_commands.items()):
            if not record.get("retryable") and monotonic() - record["at"] > 8: self.reconcile_task(task_id)
        for identity in set(self._views.values()):
            self.load(identity)
        for command, item in tuple(self.submissions.items()):
            if not item.get("returned") and monotonic() - item["at"] > 8:
                item["at"] = monotonic()
                self._read("receipt:" + command, "command_status", {"command_id": command}, lambda data, command=command: self._reconciled(command, data))
        visible_tasks = set(self._review_views.values()) | {str(item.get("task_id")) for identity in set(self._views.values()) for item in self.timelines.get(identity, []) if item.get("visible") and item.get("task_id")}
        ids = sorted(visible_tasks)[:100]
        if ids:
            known = {task_id: int(self.reviews[task_id]["task_revision"]) for task_id in ids if self.reviews.get(task_id, {}).get("task_revision", 0) > 0}
            self._read("task-updates", "task_updates", {"task_ids": ids, "known_revisions": known}, self._task_updates)
        self._drain_reviews()

    def _task_updates(self, data: dict[str, Any]) -> None:
        for item in data.get("items", []):
            task_id = str(item.get("task_id", ""))
            if task_id: self._enqueue_review(task_id)
        for task_id in data.get("missing_ids", []):
            self._review_failed(str(task_id), {"_error": {"message": "任务已不存在或已清理。"}})
        self._drain_reviews()

    def _reconciled(self, command: str, data: dict[str, Any]) -> None:
        if data.get("accepted") or data.get("task_id"):
            self._submitted(command, data)
        elif data.get("known") is False or data.get("found") is False or data.get("status") in {"NotFound", "not_found", "unknown"}:
            item = self.submissions.get(command)
            if item:
                item["state"] = "后台尚未找到回执，原文与原命令已保留"
                item["retryable"] = True
                self.timeline_changed.emit(item["conversation_id"])

    def clear_sensitive(self, epoch: int = 0) -> None:
        self.channel.invalidate()
        self.uploads.clear()
        self.timelines.clear(); self.conversations.clear(); self.cursors.clear(); self.more.clear(); self.drafts.clear()
        self.reviews.clear(); self.grants.clear(); self.accepted.clear(); self.submissions.clear(); self.task_commands.clear(); self.task_pending.clear(); self._reads.clear(); self._review_queue.clear(); self.default_id = ""
        self._review_views.clear()
        self.reviews_cleared.emit()
        self.conversations_changed.emit(); self.timeline_changed.emit(""); self.draft_changed.emit("", "", 0)
        if self.available:
            QTimer.singleShot(0, self, self.refresh_directory)
