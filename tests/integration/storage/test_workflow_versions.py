"""使用临时档案验证逐版升级、旧备份、版本预检与失败回滚。"""

from contextlib import closing
import sqlite3

import pytest

from deskpal.database_versions import MEMORY_VERSION, check_profile_versions
from deskpal.maintenance import archives
from deskpal.memory.repository import SQLiteMemoryRepository
from deskpal.scheduling import SchedulingService
from deskpal.workflow import ExecutionJournal, WorkflowStore
from deskpal.workflow.migrations import SCHEMA_VERSION, SUPPORTED_VERSIONS, read_version
from tests.support.database import sql_rows, workflow_at


def _task(db, task_id):
    db.execute("INSERT INTO task(id,request,status,created_at,updated_at) VALUES(?,'原文','Waiting','a','b')",
               (task_id,))


@pytest.mark.parametrize('version', SUPPORTED_VERSIONS[:-1])
def test_each_workflow_version_upgrades_once(tmp_path, version):
    path = tmp_path / 'workflow.sqlite3'
    original = ('a' * 64, '{ "steps" : [] }')
    with workflow_at(path, version) as db:
        _task(db, 't')
        db.execute("INSERT INTO immutableplan VALUES('p','t',?,?,0)", original)
    with closing(sqlite3.connect(path)) as db:
        db.execute('PRAGMA query_only=ON')
        assert archives._schema(db, path.name) == version
    for _ in range(2):
        with closing(WorkflowStore(path)) as store, store.read_connection() as db:
            assert read_version(db) == SCHEMA_VERSION
            assert db.execute("SELECT request FROM task WHERE id='t'").fetchone()[0] == '原文'
            assert tuple(db.execute('SELECT hash,canonical_json FROM immutableplan').fetchone()) == original
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
    backup, = tmp_path.glob('*.backup')
    assert sql_rows(backup, 'SELECT version FROM schema_version') == [(version,)]
    assert sql_rows(backup, 'SELECT hash,canonical_json FROM immutableplan') == [original]


@pytest.mark.parametrize('version', (13, 14))
def test_recent_archives_keep_version_until_open(tmp_path, version):
    source = tmp_path / 'source'
    source.mkdir()
    with workflow_at(source / 'workflow.sqlite3', version) as db:
        _task(db, 't')
    SQLiteMemoryRepository(source / 'memory.sqlite3').close()
    SchedulingService(source / 'scheduling.sqlite3').close()
    archive = tmp_path / 'archive.zip'
    archives.create_backup(source, archive, acknowledge_sensitive_data=True)
    manifest = archives.inspect_backup(archive)['manifest']
    assert next(e for e in manifest['databases'] if e['name'] == 'workflow.sqlite3')['schema_version'] == version
    target = tmp_path / 'restored'
    archives.restore_backup(archive, target, acknowledge_data_rollback=True)
    path = target / 'workflow.sqlite3'
    assert sql_rows(path, 'SELECT version FROM schema_version') == [(version,)]
    WorkflowStore(path).close()
    assert sql_rows(path, 'SELECT version FROM schema_version') == [(SCHEMA_VERSION,)]
    assert sql_rows(path, 'SELECT request FROM task') == [('原文',)]


def test_adopt_legacy_business_tables_and_freeze_origin(tmp_path):
    path = tmp_path / 'workflow.sqlite3'
    with workflow_at(path, 14) as db:
        for task_id, kind, basis in (
            ('local', 'user', '用户从桌面提交'),
            ('model', 'proactive', '{"opportunity":"free"}'),
            ('topic', 'proactive', '{"purpose":"reflection"}'),
            ('other', 'proactive', '用户从桌面提交'),
        ):
            _task(db, task_id)
            db.execute('INSERT INTO task_origin VALUES(?,?,?)', (task_id, kind, basis))
        _task(db, 'new')
        db.execute('CREATE TABLE goal_change_token(singleton INTEGER PRIMARY KEY,value INTEGER NOT NULL)')
        db.execute('INSERT INTO goal_change_token VALUES(1,42)')
        db.execute("""CREATE TABLE proposals(id TEXT PRIMARY KEY,business_key TEXT NOT NULL UNIQUE,
                   goal_id TEXT NOT NULL,accepted_task_id TEXT UNIQUE,payload TEXT NOT NULL,created_at TEXT NOT NULL)""")
        db.execute("""INSERT INTO proposals VALUES('p','key','g',NULL,'{"status":"Expired","expires_at":"old"}','a')""")
    with closing(WorkflowStore(path)) as store:
        ExecutionJournal(store).set_origin('new', 'user', '用户从桌面提交')
        with store.transaction() as db:
            db.execute("UPDATE task_origin SET basis='显示文案发生变化'")
            assert dict(db.execute('SELECT task_id,trigger_kind FROM task_origin')) == {
                'local': 'desktop', 'model': 'free_reflection', 'topic': 'reflection',
                'other': 'ordinary', 'new': 'ordinary',
            }
            with pytest.raises(sqlite3.IntegrityError):
                db.execute("UPDATE task_origin SET trigger_kind='desktop' WHERE task_id='model'")
            assert db.execute('SELECT value FROM goal_change_token').fetchone()[0] == 42
            assert tuple(db.execute('SELECT status,expires_at FROM proposals').fetchone()) == ('Expired', 'old')


def test_late_schema_error_rolls_back_including_origin(tmp_path):
    path = tmp_path / 'workflow.sqlite3'
    with workflow_at(path, 14) as db:
        _task(db, 'old')
        db.execute('CREATE TABLE proactive_review_commands(command_id TEXT PRIMARY KEY,result TEXT)')
    with pytest.raises(ValueError, match='proactive_review_commands'):
        WorkflowStore(path)
    assert sql_rows(path, 'SELECT version FROM schema_version') == [(14,)]
    assert [row[1] for row in sql_rows(path, 'PRAGMA table_info(task_origin)')] == ['task_id', 'kind', 'basis']
    assert not sql_rows(path, 'PRAGMA table_info(goal_objects)')
    assert sql_rows(path, 'SELECT request FROM task') == [('原文',)]


@pytest.mark.parametrize('damage', ['DROP TABLE proposals', 'DROP INDEX character_open_topic',
                                    'DROP INDEX proactive_pending', 'DROP TABLE work_resource'])
def test_startup_and_backup_both_refuse_broken_schema(tmp_path, damage):
    path = tmp_path / 'workflow.sqlite3'
    WorkflowStore(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.execute(damage)
        with pytest.raises(archives.MaintenanceError) as error:
            archives._schema(db, path.name)
        assert error.value.code == 'archive_schema_unsupported'
    with pytest.raises(ValueError):
        WorkflowStore(path)


@pytest.mark.parametrize('unknown', ['CREATE TABLE other(id INTEGER)', f'PRAGMA user_version={MEMORY_VERSION + 1}'])
def test_preflight_refuses_foreign_or_future_profile_before_upgrade(tmp_path, unknown):
    path = tmp_path / 'workflow.sqlite3'
    with workflow_at(path, 14):
        pass
    with closing(sqlite3.connect(tmp_path / 'memory.sqlite3')) as db:
        db.execute(unknown)
    with pytest.raises(ValueError, match='memory.sqlite3'):
        check_profile_versions(tmp_path)
    assert sql_rows(path, 'SELECT version FROM schema_version') == [(14,)]
    assert not list(tmp_path.glob('*.backup'))
    assert not (tmp_path / 'companion.sqlite3').exists()


def test_missing_schedule_table_is_not_recreated_as_empty(tmp_path):
    path = tmp_path / 'scheduling.sqlite3'
    SchedulingService(path).close()
    with closing(sqlite3.connect(path)) as db:
        db.execute('DROP TABLE calendar')
    with pytest.raises(RuntimeError, match='Incomplete scheduling'):
        SchedulingService(path)
    assert not sql_rows(path, 'PRAGMA table_info(calendar)')
