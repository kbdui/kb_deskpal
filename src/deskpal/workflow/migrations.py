"""工作流数据库的有序升级与只读验证。每个版本在这里登记一次。"""

from collections.abc import Callable
from dataclasses import dataclass
import sqlite3
from uuid import uuid4

from deskpal.tasks.models import utc_now

from . import (schema_v4, schema_v5, schema_v6, schema_v7, schema_v8, schema_v9, schema_v10,
               schema_v11, schema_v12, schema_v13, schema_v14, schema_v15)


SCHEMA_1 = (
    "CREATE TABLE schema_version(version INTEGER NOT NULL)",
    "INSERT INTO schema_version VALUES(1)",
    "CREATE TABLE task(id TEXT PRIMARY KEY,request TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,result TEXT,error TEXT,revision INTEGER NOT NULL DEFAULT 1,cancel_requested INTEGER NOT NULL DEFAULT 0,use_policy TEXT NOT NULL DEFAULT 'cloud_allowed',scrubbed INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE submission(sequence INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT NOT NULL UNIQUE REFERENCES task(id),status TEXT NOT NULL DEFAULT 'Queued')",
    "CREATE TABLE command(id TEXT PRIMARY KEY,payload_hash TEXT NOT NULL,task_id TEXT NOT NULL REFERENCES task(id))",
    "CREATE TABLE immutableplan(id TEXT PRIMARY KEY,task_id TEXT NOT NULL UNIQUE REFERENCES task(id),hash TEXT NOT NULL,canonical_json TEXT NOT NULL,scrubbed INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE attempt(id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES task(id),step_index INTEGER NOT NULL,status TEXT NOT NULL,result TEXT,review_verdict TEXT,review_evidence TEXT,UNIQUE(task_id,step_index))",
    "CREATE TABLE dependency(task_id TEXT NOT NULL REFERENCES task(id),kind TEXT NOT NULL,object_id TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(task_id,kind,object_id))",
    "CREATE INDEX dependency_object ON dependency(kind,object_id)",
    "CREATE TABLE dependency_version(kind TEXT NOT NULL,object_id TEXT NOT NULL,revision INTEGER NOT NULL,active INTEGER NOT NULL,use_policy TEXT NOT NULL,PRIMARY KEY(kind,object_id))",
    "CREATE TABLE audit_outbox(sequence INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT NOT NULL UNIQUE,event TEXT NOT NULL,task_id TEXT,data TEXT NOT NULL,delivered INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE deletionjob(id TEXT PRIMARY KEY,memory_id TEXT NOT NULL,expected_revision INTEGER NOT NULL,status TEXT NOT NULL DEFAULT 'Pending')",
    "CREATE TABLE memory_block(memory_id TEXT PRIMARY KEY)",
)

# Additive access paths for recognized schema 1 databases, including upgrades.
# Existing histories pay the index-build cost once during owned startup, inside
# the initialization transaction; snapshot reads never create or rebuild them.
_PRESENTATION_INDEXES = (
    "CREATE INDEX IF NOT EXISTS audit_task_event ON audit_outbox(task_id,event,sequence)",
    "CREATE INDEX IF NOT EXISTS task_presentation_status ON task(status,updated_at DESC,id DESC)",
    "CREATE INDEX IF NOT EXISTS task_presentation_latest ON task(updated_at DESC,id DESC)",
    "CREATE INDEX IF NOT EXISTS submission_presentation_status ON submission(status,sequence,task_id)",
)

SCHEMA_2 = (
    "ALTER TABLE task ADD COLUMN privacy_epoch INTEGER NOT NULL DEFAULT 0",
    "CREATE TABLE privacy_control(id INTEGER PRIMARY KEY CHECK(id=1),epoch INTEGER NOT NULL,blocked INTEGER NOT NULL CHECK(blocked IN (0,1)))",
    "INSERT INTO privacy_control VALUES(1,0,0)",
    "CREATE TABLE privacy_request(command_id TEXT PRIMARY KEY,payload_hash TEXT NOT NULL,job_id TEXT NOT NULL,memory_id TEXT NOT NULL,expected_revision INTEGER NOT NULL,epoch INTEGER NOT NULL)",
    "CREATE TABLE turn_ref(task_id TEXT PRIMARY KEY REFERENCES task(id),conversation_id TEXT NOT NULL,epoch INTEGER NOT NULL,sequence INTEGER NOT NULL,privacy_epoch INTEGER NOT NULL,UNIQUE(conversation_id,epoch,sequence))",
    "CREATE TABLE context_snapshot(task_id TEXT NOT NULL REFERENCES task(id),purpose TEXT NOT NULL,digest TEXT NOT NULL,items TEXT NOT NULL,PRIMARY KEY(task_id,purpose))",
    "CREATE TABLE context_dependency(task_id TEXT NOT NULL REFERENCES task(id),purpose TEXT NOT NULL,kind TEXT NOT NULL,object_id TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(task_id,purpose,kind,object_id))",
    "CREATE INDEX context_dependency_object ON context_dependency(kind,object_id)",
    "CREATE TABLE task_call_attempt(id TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES task(id),purpose TEXT NOT NULL,slot INTEGER NOT NULL,status TEXT NOT NULL,UNIQUE(task_id,purpose,slot))",
    "CREATE TABLE companion_effect_outbox(sequence INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT NOT NULL UNIQUE,task_id TEXT NOT NULL UNIQUE REFERENCES task(id),status TEXT NOT NULL,success INTEGER NOT NULL,failure INTEGER NOT NULL,epoch INTEGER NOT NULL,terminal_revision INTEGER NOT NULL,created_at TEXT NOT NULL,appraisal_version INTEGER NOT NULL DEFAULT 1)",
)


def migrate_schema_1(conn: sqlite3.Connection) -> None:
    """Called only after an online backup, inside the initialization transaction."""
    for statement in SCHEMA_2:
        conn.execute(statement)
    conn.execute("UPDATE schema_version SET version=2")


SCHEMA_3 = (
    "CREATE TABLE desktop_reminder_cursor(source TEXT PRIMARY KEY,store_id TEXT NOT NULL,generation TEXT NOT NULL,after_id INTEGER NOT NULL,anchor TEXT NOT NULL,blocked INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE desktop_reminder_inbox(id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,event_id INTEGER NOT NULL,store_id TEXT NOT NULL,generation TEXT NOT NULL,occurrence_revision INTEGER NOT NULL,due_at TEXT NOT NULL,recorded_at TEXT NOT NULL,label TEXT NOT NULL,conversation_id TEXT,task_id TEXT,acknowledged_at TEXT,delivery_state TEXT NOT NULL,UNIQUE(source,store_id,generation,event_id))",
    "CREATE TABLE desktop_resource_link(source TEXT NOT NULL,source_id TEXT NOT NULL,store_id TEXT NOT NULL,generation TEXT NOT NULL,task_id TEXT NOT NULL,conversation_id TEXT,PRIMARY KEY(source,source_id,store_id,generation))",
    "CREATE TABLE conversation(id TEXT PRIMARY KEY,kind TEXT NOT NULL CHECK(kind IN ('default','project')),title TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,timeline_revision INTEGER NOT NULL DEFAULT 1,context_epoch INTEGER NOT NULL DEFAULT 0,next_sequence INTEGER NOT NULL DEFAULT 1,next_turn INTEGER NOT NULL DEFAULT 1,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,archived_at TEXT,deleted_at TEXT)",
    "CREATE UNIQUE INDEX conversation_default ON conversation(kind) WHERE kind='default'",
    "CREATE TRIGGER conversation_keep_default BEFORE DELETE ON conversation WHEN OLD.kind='default' BEGIN SELECT RAISE(ABORT,'Default conversation cannot be deleted'); END",
    "CREATE TRIGGER conversation_fixed_default_title BEFORE UPDATE ON conversation WHEN OLD.kind='default' AND NEW.title!='日常聊天' BEGIN SELECT RAISE(ABORT,'Default conversation title is fixed'); END",
    "CREATE TRIGGER conversation_protect_default BEFORE UPDATE ON conversation WHEN OLD.kind='default' AND (NEW.kind!='default' OR NEW.deleted_at IS NOT NULL OR NEW.archived_at IS NOT NULL) BEGIN SELECT RAISE(ABORT,'Default conversation cannot be archived or deleted'); END",
    "CREATE INDEX conversation_directory ON conversation(archived_at,deleted_at,created_at,id)",
    "CREATE TABLE conversation_item(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversation(id),sequence INTEGER NOT NULL,kind TEXT NOT NULL CHECK(kind IN ('user_message','assistant_message','task_card','reminder')),task_id TEXT REFERENCES task(id),revision INTEGER NOT NULL DEFAULT 1,body TEXT NOT NULL DEFAULT '',use_policy TEXT NOT NULL DEFAULT 'cloud_allowed',created_at TEXT NOT NULL,redacted_at TEXT,UNIQUE(conversation_id,sequence))",
    "CREATE UNIQUE INDEX conversation_task_item ON conversation_item(task_id,kind) WHERE kind!='reminder'",
    "CREATE TABLE conversation_item_source(item_id TEXT NOT NULL REFERENCES conversation_item(id) ON DELETE CASCADE,source_kind TEXT NOT NULL,source_id TEXT NOT NULL,source_revision INTEGER NOT NULL,use_policy TEXT NOT NULL,PRIMARY KEY(item_id,source_kind,source_id))",
    "CREATE INDEX conversation_source_object ON conversation_item_source(source_kind,source_id)",
    "CREATE TABLE conversation_turn(task_id TEXT PRIMARY KEY REFERENCES task(id),refs TEXT NOT NULL DEFAULT '[]',facts TEXT NOT NULL DEFAULT '[]',published INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE conversation_receipt(command_id TEXT PRIMARY KEY,payload_hash TEXT NOT NULL,operation TEXT NOT NULL,conversation_id TEXT NOT NULL REFERENCES conversation(id),result_identity TEXT NOT NULL)",
    "CREATE TABLE conversation_cleanup(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversation(id),operation TEXT NOT NULL,status TEXT NOT NULL,affected_count INTEGER NOT NULL,created_at TEXT NOT NULL,pending_tasks TEXT NOT NULL DEFAULT '[]')",
)


def migrate_schema_2(conn: sqlite3.Connection) -> None:
    """Schema 3 is one atomic migration, including managed asset metadata."""
    from deskpal.assets.schema import ASSET_SCHEMA

    for statement in (*SCHEMA_3, *ASSET_SCHEMA):
        conn.execute(statement)
    now = utc_now().isoformat()
    conn.execute("INSERT INTO conversation(id,kind,title,created_at,updated_at) VALUES(?,'default','日常聊天',?,?)", (str(uuid4()), now, now))
    conn.execute("UPDATE schema_version SET version=3")


def _initialize(db: sqlite3.Connection) -> None:
    for statement in SCHEMA_1:
        db.execute(statement)


def _require_tables(names: str) -> Callable[[sqlite3.Connection], None]:
    required = frozenset(names.split())

    def check(db: sqlite3.Connection) -> None:
        found = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required <= found:
            raise ValueError("Missing workflow tables: " + ", ".join(sorted(required - found)))

    return check


@dataclass(frozen=True)
class Migration:
    version: int
    apply: Callable[[sqlite3.Connection], None]
    validate: Callable[[sqlite3.Connection], None]


# 每一步以目标版本命名。后续版本扩充旧表时，按被检查的实际版本选择列布局。
MIGRATIONS = (
    Migration(1, _initialize, _require_tables(
        'schema_version task submission command immutableplan attempt dependency dependency_version '
        'audit_outbox deletionjob memory_block')),
    Migration(2, migrate_schema_1, _require_tables(
        'privacy_control privacy_request turn_ref context_snapshot context_dependency '
        'task_call_attempt companion_effect_outbox')),
    Migration(3, migrate_schema_2, _require_tables(
        'desktop_reminder_cursor desktop_reminder_inbox desktop_resource_link conversation conversation_item '
        'conversation_item_source conversation_turn conversation_receipt conversation_cleanup asset appearance_profile')),
    Migration(4, schema_v4.migrate_schema_3, schema_v4.validate),
    Migration(5, schema_v5.migrate_schema_4, schema_v5.validate),
    Migration(6, schema_v6.migrate_schema_5, schema_v6.validate),
    Migration(7, schema_v7.migrate_schema_6, schema_v7.validate),
    Migration(8, schema_v8.migrate_schema_7, schema_v8.validate),
    Migration(9, schema_v9.migrate_schema_8, schema_v9.validate),
    Migration(10, schema_v10.migrate_schema_9, schema_v10.validate),
    Migration(11, schema_v11.migrate_schema_10, schema_v11.validate),
    Migration(12, schema_v12.migrate_schema_11, schema_v12.validate),
    Migration(13, schema_v13.migrate_schema_12, schema_v13.validate),
    Migration(14, schema_v14.migrate_schema_13, schema_v14.validate),
    Migration(15, schema_v15.migrate_schema_14, schema_v15.validate),
)
SCHEMA_VERSION = MIGRATIONS[-1].version
SUPPORTED_VERSIONS = tuple(step.version for step in MIGRATIONS)
if SUPPORTED_VERSIONS != tuple(range(1, SCHEMA_VERSION + 1)):
    raise RuntimeError("Workflow migrations must be contiguous and ordered")


def read_version(db: sqlite3.Connection) -> int:
    """仅完全空的数据库可以从 0 开始。不对缺版本标识的现有档案猜测版本。"""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone():
        if db.execute("SELECT 1 FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'").fetchone():
            raise ValueError("Workflow database has no recognized schema version")
        if db.execute("PRAGMA user_version").fetchone()[0] != 0:
            raise ValueError("Unsupported workflow schema version")
        return 0
    rows = db.execute("SELECT version FROM schema_version LIMIT 2").fetchall()
    if len(rows) != 1 or type(rows[0][0]) is not int or rows[0][0] not in SUPPORTED_VERSIONS:
        raise ValueError("Unsupported workflow schema version")
    return rows[0][0]


def validate_schema(db: sqlite3.Connection) -> int:
    """只读路径供启动、归档、恢复共用。绝不补表或改版本。"""
    version = read_version(db)
    if not version:
        raise ValueError("Missing workflow schema")
    for step in MIGRATIONS[:version]:
        if step.version == 4 and version >= 15:
            schema_v4.validate(db, origin_extensions=('trigger_kind',))
        elif step.version == 5 and version >= 10:
            schema_v5.validate(db, attention_extensions=frozenset({'repeat_hours'}))
        else:
            step.validate(db)
    return version


def upgrade(db: sqlite3.Connection, expected: int) -> None:
    """备份完成后由存储层持有写事务。任何一步失败都会回滚到原版本。"""
    if not db.in_transaction or read_version(db) != expected:
        raise ValueError("Workflow version changed before upgrade")
    if expected and expected < SCHEMA_VERSION:
        validate_schema(db)
    for step in MIGRATIONS[expected:]:
        step.apply(db)
        if read_version(db) != step.version:
            raise ValueError(f"Migration did not publish workflow version {step.version}")
    for statement in _PRESENTATION_INDEXES:
        db.execute(statement)
    validate_schema(db)
