"""Project 数据根内的 Workspace 权威存储与旧库导入。"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .projects import require_project
from .storage import SubjectError, transaction

FILE = ".ghrah-workspaces.sqlite3"
APPLICATION_ID = 0x47485753
SCHEMA = (
    "CREATE TABLE meta (revision INTEGER NOT NULL)",
    """CREATE TABLE mounts (
        workspace_id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
        is_default INTEGER NOT NULL CHECK (is_default IN (0, 1))
    )""",
    "CREATE UNIQUE INDEX default_mount ON mounts (is_default) WHERE is_default = 1",
    """CREATE TABLE agents (
        agent_id TEXT PRIMARY KEY, workspace_id TEXT, subpath TEXT,
        read_roots TEXT NOT NULL DEFAULT '[]', write_roots TEXT NOT NULL DEFAULT '[]'
    )""",
    """CREATE TABLE requests (
        principal TEXT NOT NULL, action TEXT NOT NULL, request_id TEXT NOT NULL,
        arguments TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY (principal, action, request_id)
    )""",
)


def project_data_base(db: sqlite3.Connection) -> Path:
    """以 Project 数据库的既有发行版数据根分配项目子目录。"""
    return Path(db.execute("PRAGMA database_list").fetchone()["file"]).parent / "projects"


@contextmanager
def open_workspace(
    db: sqlite3.Connection, project_id: str, *, base: Path, writable: bool = False
) -> Iterator[sqlite3.Connection]:
    """打开项目自己的 Workspace 数据库，提交后才切换到项目级记录。"""
    require_project(db, project_id, writable=writable)
    root = base / project_id
    path = root / FILE
    if any(item.is_symlink() for item in (base, root, path)):
        raise SubjectError("STORAGE_UNAVAILABLE", "项目 Workspace 数据根不能是符号链接")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, isolation_level=None, timeout=0.25)) as workspace:
        workspace.row_factory = sqlite3.Row
        workspace.execute("PRAGMA synchronous = FULL")
        version = workspace.execute("PRAGMA user_version").fetchone()[0]
        owner = workspace.execute("PRAGMA application_id").fetchone()[0]
        if (owner, version) == (0, 0):
            if workspace.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                raise SubjectError("STORAGE_UNAVAILABLE", "拒绝初始化未知的非空 Workspace 数据库")
            _migrate(db, workspace, project_id)
            version = 1
        elif owner != APPLICATION_ID or version not in (1, 2, 3):
            raise SubjectError("STORAGE_UNAVAILABLE", "项目 Workspace 数据版本不兼容")
        if version == 1:
            with transaction(workspace):
                workspace.execute(
                    "ALTER TABLE mounts ADD COLUMN read_only INTEGER NOT NULL DEFAULT 0 "
                    "CHECK (read_only IN (0, 1))"
                )
                workspace.execute("ALTER TABLE mounts ADD COLUMN directory_id TEXT")
                for row in workspace.execute("SELECT workspace_id, path FROM mounts").fetchall():
                    workspace.execute(
                        "UPDATE mounts SET directory_id = ? WHERE workspace_id = ?",
                        (directory_id(Path(row["path"])), row["workspace_id"]),
                    )
                workspace.execute("PRAGMA user_version = 2")
        if version < 3:
            with transaction(workspace):
                workspace.execute(
                    "ALTER TABLE mounts ADD COLUMN direct_create INTEGER NOT NULL DEFAULT 0 "
                    "CHECK (direct_create IN (0, 1))"
                )
                workspace.execute("PRAGMA user_version = 3")
        yield workspace


def directory_id(path: Path) -> str | None:
    """记录本机目录设备与文件编号，避免同路径换目录继承旧授权。"""
    try:
        info = path.stat(follow_symlinks=False)
    except OSError:
        return None
    return f"{info.st_dev}:{info.st_ino}"


def _migrate(db: sqlite3.Connection, workspace: sqlite3.Connection, project_id: str) -> None:
    legacy = db.execute(
        "SELECT workspace_revision FROM projects WHERE project_id = ?", (project_id,)
    ).fetchone()
    if legacy is None:
        raise SubjectError("NOT_FOUND", "项目不存在")
    mounts = db.execute(
        """
        SELECT m.workspace_id, w.path, m.name, m.is_default FROM project_workspaces m
        JOIN workspaces w USING (workspace_id) WHERE m.project_id = ?
        """,
        (project_id,),
    )
    requests = db.execute(
        """SELECT * FROM requests WHERE action = 'workspace_attach'
        AND json_extract(arguments, '$.project_id') = ?""",
        (project_id,),
    )
    with transaction(workspace):
        for statement in SCHEMA:
            workspace.execute(statement)
        workspace.execute("INSERT INTO meta VALUES (?)", (legacy["workspace_revision"],))
        workspace.executemany("INSERT INTO mounts VALUES (?, ?, ?, ?)", mounts)
        workspace.executemany("INSERT INTO requests VALUES (?, ?, ?, ?, ?)", requests)
        workspace.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        workspace.execute("PRAGMA user_version = 1")


def current_revision(db: sqlite3.Connection) -> int:
    """读取挂载、工作目录和路径授权共同使用的修订。"""
    return db.execute("SELECT revision FROM meta").fetchone()[0]


def bump_revision(db: sqlite3.Connection) -> int:
    """在同一事务内推进 Workspace 配置修订。"""
    return db.execute("UPDATE meta SET revision = revision + 1 RETURNING revision").fetchone()[0]
