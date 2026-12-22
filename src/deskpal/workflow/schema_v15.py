"""工作流 15。统一管理用户目标、主动提案与事件收件箱，显式存储任务触发方式。"""

import sqlite3


_FIELDS = {
    'goal_objects': 'kind id goal_id payload created_at',
    'goal_commands': 'command_id fingerprint kind result',
    'goal_change_token': 'singleton value',
    'proposals': 'id business_key goal_id accepted_task_id payload created_at status expires_at',
    'proposal_commands': 'command_id fingerprint proposal_id task_id result',
    'proactive_cursor': 'stream store_id generation received_id anchor status error',
    'proactive_inbox': 'sequence delivery_key payload scopes scope_offset status outcomes',
    'proactive_review_budget': 'stream end_id remaining',
    'proactive_review_commands': 'command_id fingerprint result',
}
_INDEXES = {
    'goal_scope': ('goal_objects', 'kind goal_id created_at id'),
    'proposal_order': ('proposals', 'created_at id'),
    'proposal_status_order': ('proposals', 'status created_at id'),
    'proposal_expiry': ('proposals', 'status expires_at'),
    'proactive_pending': ('proactive_inbox', 'status sequence'),
}


def migrate_schema_14(db: sqlite3.Connection) -> None:
    # 仅迁移历史记录时识别旧桌面标记。新任务必须由桌面入口显式登记。
    db.execute("""ALTER TABLE task_origin ADD COLUMN trigger_kind TEXT NOT NULL DEFAULT 'ordinary'
        CHECK(trigger_kind='ordinary' OR (kind='user' AND trigger_kind='desktop')
              OR (kind='proactive' AND trigger_kind IN ('free_reflection','reflection')))""")
    db.execute("""UPDATE task_origin SET trigger_kind=CASE
        WHEN kind='user' AND basis='用户从桌面提交' THEN 'desktop'
        WHEN kind='proactive' AND json_valid(basis) THEN CASE
            WHEN json_extract(basis,'$.opportunity')='free' THEN 'free_reflection'
            WHEN json_extract(basis,'$.purpose')='reflection' THEN 'reflection'
            ELSE 'ordinary' END
        ELSE 'ordinary' END""")

    # 老档案可能从未启动过这些服务，或只创建了其中一部分。保留原行和序列号。
    db.execute("""CREATE TABLE IF NOT EXISTS goal_objects (
        kind TEXT NOT NULL, id TEXT PRIMARY KEY, goal_id TEXT NOT NULL,
        payload TEXT NOT NULL, created_at TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS goal_scope ON goal_objects(kind,goal_id,created_at,id)")
    db.execute("""CREATE TABLE IF NOT EXISTS goal_commands (
        command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
        kind TEXT NOT NULL, result TEXT NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS goal_change_token (singleton INTEGER PRIMARY KEY CHECK(singleton=1), value INTEGER NOT NULL)")
    db.execute("INSERT OR IGNORE INTO goal_change_token VALUES (1,0)")
    db.execute("""CREATE TABLE IF NOT EXISTS proposals (
        id TEXT PRIMARY KEY, business_key TEXT NOT NULL UNIQUE, goal_id TEXT NOT NULL,
        accepted_task_id TEXT UNIQUE, payload TEXT NOT NULL, created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'Pending', expires_at TEXT NOT NULL DEFAULT '')""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(proposals)")}
    if "status" not in columns:
        db.execute("ALTER TABLE proposals ADD COLUMN status TEXT NOT NULL DEFAULT 'Pending'")
        db.execute("ALTER TABLE proposals ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE proposals SET status=json_extract(payload,'$.status'),expires_at=json_extract(payload,'$.expires_at')")
    db.execute("CREATE INDEX IF NOT EXISTS proposal_order ON proposals(created_at,id)")
    db.execute("CREATE INDEX IF NOT EXISTS proposal_status_order ON proposals(status,created_at,id)")
    db.execute("CREATE INDEX IF NOT EXISTS proposal_expiry ON proposals(status,expires_at)")
    db.execute("""CREATE TABLE IF NOT EXISTS proposal_commands (
        command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
        proposal_id TEXT NOT NULL, task_id TEXT, result TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS proactive_cursor (
        stream TEXT PRIMARY KEY, store_id TEXT NOT NULL, generation TEXT NOT NULL,
        received_id INTEGER NOT NULL, anchor TEXT NOT NULL, status TEXT NOT NULL,
        error TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS proactive_inbox (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, delivery_key TEXT NOT NULL UNIQUE,
        payload TEXT NOT NULL, scopes TEXT NOT NULL, scope_offset INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'Pending', outcomes TEXT NOT NULL DEFAULT '[]')""")
    db.execute("CREATE INDEX IF NOT EXISTS proactive_pending ON proactive_inbox(status,sequence)")
    db.execute("""CREATE TABLE IF NOT EXISTS proactive_review_budget (
        stream TEXT PRIMARY KEY, end_id INTEGER NOT NULL, remaining INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS proactive_review_commands (
        command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL)""")
    db.execute("UPDATE schema_version SET version=15")


def validate(db: sqlite3.Connection) -> None:
    for table, fields in _FIELDS.items():
        if [r[1] for r in db.execute(f'PRAGMA table_info({table})')] != fields.split():
            raise ValueError('Invalid workflow schema 15: ' + table)
    indexes = {r[0]: r[1] for r in db.execute("SELECT name,tbl_name FROM sqlite_master WHERE type='index'")}
    for name, (table, columns) in _INDEXES.items():
        if indexes.get(name) != table or [r[2] for r in db.execute(f'PRAGMA index_info({name})')] != columns.split():
            raise ValueError('Invalid workflow index: ' + name)
    if not db.execute("SELECT 1 FROM goal_change_token WHERE singleton=1").fetchone():
        raise ValueError('Missing goal change token')
