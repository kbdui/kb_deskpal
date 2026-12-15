"""Persist an optional interval on an existing follow-up schedule."""

import sqlite3


def migrate_schema_9(conn: sqlite3.Connection) -> None:
    conn.execute("""ALTER TABLE attention ADD COLUMN repeat_hours INTEGER
        CHECK(repeat_hours IS NULL OR (typeof(repeat_hours)='integer' AND repeat_hours BETWEEN 1 AND 720))""")
    conn.execute("UPDATE schema_version SET version=10")


def validate(conn: sqlite3.Connection) -> None:
    if 'repeat_hours' not in {row[1] for row in conn.execute('PRAGMA table_info(attention)')}:
        raise ValueError('Incomplete workflow schema 10')
