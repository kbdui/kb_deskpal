"""按消息保存不可变的本地附件快照。时间线和命令回执只传元数据。"""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

MAX_ONE = 8 * 1024 * 1024
MAX_TOTAL = 12 * 1024 * 1024
MAX_TEXT = 65536
MAX_COUNT = 4
IMAGE_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class UploadError(ValueError):
    """仅使用固定的安全提示。"""


@dataclass(frozen=True)
class Upload:
    name: str
    content: bytes = field(repr=False)
    text: str = field(default="", repr=False)
    mime: str = ""

    def meta(self) -> dict:
        return dict(name=self.name, size=len(self.content), image=bool(self.mime))


def validate(files: tuple[Upload, ...]) -> None:
    if not isinstance(files, tuple) or any(not isinstance(f, Upload) for f in files):
        raise UploadError("附件格式无效。")
    if len(files) > MAX_COUNT or sum(len(f.content) for f in files) > MAX_TOTAL:
        raise UploadError("每项任务最多 4 个附件，合计不超过 12 MiB，含补充回答。")
    if sum(len(f.text.encode()) for f in files) > MAX_TEXT:
        raise UploadError("附件正文合计超过 64 KiB，请按章节或页码拆分后发送。")
    for f in files:
        if (
            not 0 < len(f.content) <= MAX_ONE
            or not f.name
            or len(f.name) > 180
            or any(ord(c) < 32 or c in '/\\:*?"<>|\u202e' for c in f.name)
            or not (f.mime or f.text.strip())
            or f.mime != IMAGE_TYPES.get(Path(f.name).suffix.lower(), "")
        ):
            raise UploadError("附件名称或内容无效，单个文件最多 8 MiB。")


def bind(db: sqlite3.Connection, task: str, item: str, files: tuple[Upload, ...], *, replay=False) -> None:
    validate(files)
    if replay:
        stored = list(
            db.execute("SELECT name,digest FROM chat_upload WHERE item_id=? ORDER BY rowid", (item,))
        )
        if [tuple(row) for row in stored] != [(f.name, hashlib.sha256(f.content).hexdigest()) for f in files]:
            raise UploadError("重试时附件已变化，请重新提交。")
        return
    if not files:
        return
    total, size, length = db.execute(
        """SELECT count(*),coalesce(sum(length(content)),0),
        coalesce(sum(length(CAST(extracted AS BLOB))),0) FROM chat_upload WHERE task_id=?""",
        (task,),
    ).fetchone()
    if (
        total + len(files) > MAX_COUNT
        or size + sum(len(f.content) for f in files) > MAX_TOTAL
        or (length + sum(len(f.text.encode()) for f in files) > MAX_TEXT)
    ):
        raise UploadError("补充后超出任务附件限额，请减少文件或作为新话题发送。")
    for f in files:
        db.execute(
            "INSERT INTO chat_upload VALUES(?,?,?,?,?,?,?,?)",
            (
                uuid4().hex,
                task,
                item,
                f.name,
                f.mime,
                hashlib.sha256(f.content).hexdigest(),
                f.content,
                f.text,
            ),
        )


def metadata(db: sqlite3.Connection, items: list[str]) -> dict[str, list[dict]]:
    """按页取附件目录，避免每次刷新逐条查询或读取大文件。"""
    grouped = {}
    if items:
        marks = ",".join("?" for _ in items)
        for item, uid, name, size, mime in db.execute(
            f"SELECT item_id,id,name,length(content),mime FROM chat_upload WHERE item_id IN ({marks}) ORDER BY rowid",
            items,
        ):
            grouped.setdefault(item, []).append(dict(id=uid, name=name, size=size, image=bool(mime)))
    return grouped


def lookup(db: sqlite3.Connection, conversation: str, item: str, identity: str) -> Upload:
    row = db.execute(
        """SELECT u.name,u.content,u.extracted,u.mime FROM chat_upload u
        JOIN turn_ref r ON r.task_id=u.task_id JOIN conversation c ON c.id=r.conversation_id
        JOIN task t ON t.id=u.task_id WHERE c.id=? AND c.deleted_at IS NULL AND c.context_epoch=r.epoch
        AND t.scrubbed=0 AND u.item_id=? AND u.id=?""",
        (conversation, item, identity),
    ).fetchone()
    if row is None:
        raise KeyError(identity)
    file = Upload(*row)
    validate((file,))
    return file


def planning_files(db: sqlite3.Connection, task: str) -> tuple[str, tuple[tuple[str, bytes], ...]]:
    """仅为正在处理该消息的规划请求组装材料，不放入任务正文或长期记忆提示。"""
    data, images = [], []
    for name, mime, content, text, item in db.execute(
        """SELECT name,mime,CASE WHEN mime!='' THEN content END,
        extracted,item_id FROM chat_upload WHERE task_id=? ORDER BY rowid""",
        (task,),
    ):
        entry = dict(name=name, source="补充回答" if item.startswith("supplement:") else "原始消息")
        if mime:
            images.append((mime, content))
            entry["image_index"] = len(images)
        else:
            entry["text"] = text
        data.append(entry)
    if not data:
        return "", ()
    return "\n\n[本任务附件]\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":")), tuple(images)
