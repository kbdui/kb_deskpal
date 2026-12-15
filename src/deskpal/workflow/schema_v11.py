"""周期实例、长任务进度和角色主题与现有工作流共用事务。"""
import sqlite3


def migrate_schema_10(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS attention_run(
        task_id TEXT PRIMARY KEY REFERENCES task(id), attention_id TEXT NOT NULL REFERENCES attention(id),
        scheduled_at TEXT NOT NULL, attempt INTEGER NOT NULL, settled_at TEXT, outcome TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS attention_runs ON attention_run(attention_id,scheduled_at)")
    db.execute("""INSERT OR IGNORE INTO attention_run(task_id,attention_id,scheduled_at,attempt)
        SELECT task_id,id,due_at,attempts FROM attention WHERE task_id IS NOT NULL AND status='running'""")
    db.execute("""CREATE TABLE IF NOT EXISTS work_checkpoint(
        attention_id TEXT PRIMARY KEY REFERENCES attention(id), source_task TEXT NOT NULL UNIQUE REFERENCES task(id),
        root_task TEXT NOT NULL REFERENCES task(id), stage INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS interest_topic(
        id TEXT PRIMARY KEY, source_task TEXT NOT NULL REFERENCES task(id), origin TEXT NOT NULL,
        title TEXT NOT NULL, understanding TEXT NOT NULL, progress TEXT NOT NULL, question TEXT NOT NULL,
        motivation TEXT NOT NULL, next_action TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','paused','ended')),
        revision INTEGER NOT NULL, updated_at TEXT NOT NULL, use_policy TEXT NOT NULL,
        attention_id TEXT REFERENCES attention(id))""")
    db.execute("CREATE INDEX IF NOT EXISTS interest_active ON interest_topic(status,updated_at)")
    db.execute("UPDATE schema_version SET version=11")


def validate(db: sqlite3.Connection) -> None:
    for table, fields in {
        'attention_run': 'task_id attention_id scheduled_at attempt settled_at outcome',
        'work_checkpoint': 'attention_id source_task root_task stage',
        'interest_topic': 'id source_task origin title understanding progress question motivation next_action status revision updated_at use_policy attention_id'
    }.items():
        if set(fields.split()) != {row[1] for row in db.execute('PRAGMA table_info(' + table + ')')}:
            raise ValueError('Invalid workflow schema 11: ' + table)
