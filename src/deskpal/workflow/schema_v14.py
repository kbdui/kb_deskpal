"""角色的自主目标。每次安排绑定目标版本，调度状态、时间与工作回执仍归原表。"""

import sqlite3


def migrate_schema_13(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS character_goal(
        id TEXT PRIMARY KEY, topic_id TEXT REFERENCES interest_topic(id) ON DELETE SET NULL,
        source_task TEXT NOT NULL REFERENCES task(id), last_task TEXT REFERENCES task(id),
        title TEXT NOT NULL, motivation TEXT NOT NULL, success_criteria TEXT NOT NULL,
        progress TEXT NOT NULL, next_action TEXT NOT NULL, decision_reason TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','paused','completed','abandoned')),
        user_paused INTEGER NOT NULL CHECK(user_paused IN (0,1)),
        revision INTEGER NOT NULL CHECK(revision>0), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        use_policy TEXT NOT NULL, workspace_key TEXT NOT NULL)"""
    )
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS character_open_title
        ON character_goal(title COLLATE NOCASE) WHERE status IN ('active','paused')"""
    )
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS character_open_topic
        ON character_goal(topic_id) WHERE status IN ('active','paused')"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS character_goal_step(
        attention_id TEXT PRIMARY KEY REFERENCES attention(id),
        goal_id TEXT NOT NULL REFERENCES character_goal(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL, source_task TEXT REFERENCES task(id))"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS goal_steps ON character_goal_step(goal_id,revision)")
    db.execute("UPDATE schema_version SET version=14")


def validate(db: sqlite3.Connection) -> None:
    for table, fields in {
        'character_goal': 'id topic_id source_task last_task title motivation success_criteria progress next_action '
        'decision_reason status user_paused revision created_at updated_at use_policy workspace_key',
        'character_goal_step': 'attention_id goal_id revision source_task',
    }.items():
        if [r[1] for r in db.execute('PRAGMA table_info(' + table + ')')] != fields.split():
            raise ValueError('Invalid workflow schema 14: ' + table)
    # 两条唯一约束保护仍在进行的角色目标，缺失时不能继续写入。
    indexes = {row[1]: (row[2], row[4]) for row in db.execute("PRAGMA index_list(character_goal)")}
    for name, column in (('character_open_title', 'title'), ('character_open_topic', 'topic_id')):
        if indexes.get(name) != (1, 1) or [r[2] for r in db.execute(f"PRAGMA index_info({name})")] != [column]:
            raise ValueError('Invalid character goal index: ' + name)
