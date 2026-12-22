"""档案文件名及其支持的 SQLite 版本。移动访问凭据和配置不属于角色备份。"""

from contextlib import closing
from pathlib import Path
import sqlite3

DATABASES = ("workflow.sqlite3", "memory.sqlite3", "scheduling.sqlite3", "companion.sqlite3")
PLUGIN_DATABASES = ('plugin_qq.sqlite3',)

# 各库独立演进。工作流的版本范围由 workflow.migrations 中已登记的步骤决定。
MEMORY_VERSION = 4
SCHEDULING_VERSION = 1
COMPANION_VERSION = 5
QQ_VERSION = 3
SCHEDULING_TABLES = frozenset({'calendar', 'timers', 'events', 'scheduling_identity'})
USER_VERSIONS = {
    'memory.sqlite3': range(1, MEMORY_VERSION + 1),
    'scheduling.sqlite3': range(1, SCHEDULING_VERSION + 1),
    'companion.sqlite3': range(1, COMPANION_VERSION + 1),
    'plugin_qq.sqlite3': range(1, QQ_VERSION + 1),
}


def check_profile_versions(directory: Path) -> None:
    """持有档案锁后先检查整组核心库，避免在发现未来版本之前升级其他库。"""
    from .workflow.migrations import read_version

    for name in DATABASES:
        path = directory / name
        if not path.exists():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            if name == DATABASES[0]:
                read_version(db)
                continue
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"
            ).fetchone():
                continue
            if version not in USER_VERSIONS[name]:
                raise ValueError(f"Unsupported database version: {name} ({version})")
