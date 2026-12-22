"""原始附件与提取正文均保存在当前角色的工作流库。"""

import sqlite3


def migrate_schema_11(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS chat_upload(
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES task(id) ON DELETE CASCADE,
        item_id TEXT NOT NULL, name TEXT NOT NULL, mime TEXT NOT NULL, digest TEXT NOT NULL,
        content BLOB NOT NULL, extracted TEXT NOT NULL)"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS upload_message ON chat_upload(item_id)")
    db.execute("CREATE INDEX IF NOT EXISTS upload_task ON chat_upload(task_id)")
    db.execute("UPDATE schema_version SET version=12")


def validate(db: sqlite3.Connection) -> None:
    if [r[1] for r in db.execute("PRAGMA table_info(chat_upload)")] != (
        "id task_id item_id name mime digest content extracted".split()
    ):
        raise ValueError("Invalid chat attachment schema")
