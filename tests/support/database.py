"""Read assertions over synthetic SQLite fixtures."""
from contextlib import closing, contextmanager
import sqlite3

def sql_rows(path, sql, parameters=()):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql, parameters).fetchall()


@contextmanager
def workflow_at(path, version):
    """按正式顺序创建指定版本的空库，不从新版删表伪造旧库。"""
    from deskpal.workflow.migrations import MIGRATIONS, SUPPORTED_VERSIONS, validate_schema

    assert version in SUPPORTED_VERSIONS and not path.exists()
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        for step in MIGRATIONS[:version]:
            step.apply(db)
        assert validate_schema(db) == version
        yield db
