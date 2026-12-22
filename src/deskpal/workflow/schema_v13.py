"""阶段进度和资料只存引用，状态由 attention 与 task 提供唯一真相。"""
import sqlite3


def migrate_schema_12(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS work_item(
        root_task TEXT PRIMARY KEY REFERENCES task(id),
        origin TEXT NOT NULL CHECK(origin IN ('desktop','user','character')),
        criteria TEXT NOT NULL, workspace_key TEXT NOT NULL,
        topic_id TEXT REFERENCES interest_topic(id) ON DELETE SET NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS work_stage(
        attention_id TEXT PRIMARY KEY REFERENCES work_checkpoint(attention_id),
        root_task TEXT NOT NULL REFERENCES work_item(root_task) ON DELETE CASCADE,
        number INTEGER NOT NULL CHECK(number>0), progress TEXT NOT NULL,
        UNIQUE(root_task,number))""")
    db.execute("""CREATE TABLE IF NOT EXISTS work_resource(
        attention_id TEXT NOT NULL REFERENCES work_stage(attention_id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('upload','receipt','artifact')),
        resource_id TEXT NOT NULL, PRIMARY KEY(attention_id,kind,resource_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS topic_visit(
        topic_id TEXT PRIMARY KEY REFERENCES interest_topic(id) ON DELETE CASCADE,
        visited_at TEXT NOT NULL)""")
    # 旧续办没有资料快照，保留原调度和权限，绝不事后给它补授权。
    db.execute("CREATE INDEX IF NOT EXISTS work_root ON work_checkpoint(root_task,stage)")
    db.execute("CREATE INDEX IF NOT EXISTS work_due ON attention(method,status,due_at)")
    db.execute("UPDATE schema_version SET version=13")


def validate(db: sqlite3.Connection) -> None:
    for table, fields in {
        'work_item': 'root_task origin criteria workspace_key topic_id',
        'work_stage': 'attention_id root_task number progress',
        'work_resource': 'attention_id kind resource_id',
        'topic_visit': 'topic_id visited_at',
    }.items():
        if [r[1] for r in db.execute('PRAGMA table_info(' + table + ')')] != fields.split():
            raise ValueError('Invalid workflow schema 13: ' + table)
