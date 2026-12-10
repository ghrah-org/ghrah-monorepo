"""Project 管理的版本化 SQLite 存储与写入回执。"""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from ghrah.persistence.file_lock import file_lock

APPLICATION_ID = 0x4748504A
SCHEMA_VERSION = 9
SCHEMA = """
CREATE TABLE projects (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 0,
    workspace_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE rooms (
    room_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    name TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX rooms_by_project ON rooms (project_id, room_id);
CREATE TABLE workspaces (
    workspace_id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE
);
CREATE TABLE project_workspaces (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    name TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0, 1)),
    PRIMARY KEY (project_id, workspace_id)
);
CREATE UNIQUE INDEX default_workspace ON project_workspaces (project_id) WHERE is_default = 1;
CREATE TABLE requests (
    principal TEXT NOT NULL,
    action TEXT NOT NULL,
    request_id TEXT NOT NULL,
    arguments TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (principal, action, request_id)
);
"""

TEMPLATE_SCHEMA = """
CREATE TABLE agent_templates (
    template_id TEXT PRIMARY KEY,
    namespace TEXT NOT NULL,
    name TEXT NOT NULL,
    latest_revision INTEGER NOT NULL,
    archived_at TEXT,
    UNIQUE (namespace, name)
);
CREATE TABLE agent_template_revisions (
    template_id TEXT NOT NULL REFERENCES agent_templates(template_id),
    revision INTEGER NOT NULL,
    config TEXT NOT NULL CHECK (json_valid(config)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (template_id, revision)
);
"""

AGENT_SCHEMA = """
CREATE TABLE project_agents (
    agent_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    template_id TEXT NOT NULL,
    template_revision INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    FOREIGN KEY (template_id, template_revision)
        REFERENCES agent_template_revisions(template_id, revision)
);
CREATE INDEX agents_by_project ON project_agents(project_id, agent_id);
CREATE TABLE agent_creations (
    principal TEXT NOT NULL,
    request_id TEXT NOT NULL,
    input TEXT NOT NULL,
    core_request_id TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL,
    agent_id TEXT REFERENCES project_agents(agent_id),
    PRIMARY KEY (principal, request_id)
);
"""


ROOM_MEMBERS_SCHEMA = """
CREATE TABLE room_members (
    room_id TEXT NOT NULL REFERENCES rooms(room_id),
    agent_id TEXT NOT NULL REFERENCES project_agents(agent_id),
    session_id TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    PRIMARY KEY (room_id, agent_id)
);
"""


ROOM_ATTACHMENTS_SCHEMA = """
CREATE TABLE room_attachments (
    attachment_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    room_id TEXT NOT NULL REFERENCES rooms(room_id),
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (size > 0 AND size = length(content)),
    content BLOB NOT NULL
);
"""

PROJECT_RECOVERY_UPGRADE = """
ALTER TABLE projects ADD COLUMN on_restart TEXT NOT NULL DEFAULT 'resume'
    CHECK (on_restart IN ('resume', 'pause', 'drop'));
"""


ROOM_BRANCH_UPGRADE = "ALTER TABLE room_members ADD COLUMN default_branch_id TEXT;"
AGENT_DELETION_UPGRADE = """
CREATE TABLE agent_deletions (
    agent_id TEXT PRIMARY KEY REFERENCES project_agents(agent_id),
    finished INTEGER NOT NULL DEFAULT 0 CHECK (finished IN (0, 1))
);
"""

APPEARANCE_UPGRADE = """
CREATE TABLE instance_appearance (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    revision INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'system' CHECK (mode IN ('system', 'light', 'dark')),
    text_scale INTEGER NOT NULL DEFAULT 100 CHECK (text_scale IN (90, 100, 110, 125)),
    transparency INTEGER NOT NULL DEFAULT 65 CHECK (transparency BETWEEN 0 AND 100),
    image_id TEXT,
    filename TEXT,
    mime TEXT,
    width INTEGER,
    height INTEGER,
    content BLOB
);
INSERT INTO instance_appearance (singleton) VALUES (1);
"""


class SubjectError(ValueError):
    """可投影到 Scheme 和 Web 接口的领域错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Write:
    """应用服务的写入结果与提交事实。"""

    value: dict
    changed: bool


@contextmanager
def open_database(path: Path) -> Iterator[sqlite3.Connection]:
    """独占打开并在事务内升级 Subject 数据库。"""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as resources:
        try:
            resources.enter_context(file_lock(path.with_suffix(".lock")))
        except BlockingIOError as exc:
            raise ValueError("Project 数据根已有运行实例") from exc
        with closing(sqlite3.connect(path, isolation_level=None, timeout=0.25)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            owner = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if (owner, version) == (0, 0) and db.execute(
                "SELECT 1 FROM sqlite_schema LIMIT 1"
            ).fetchone() is None:
                db.executescript(
                    f"BEGIN IMMEDIATE; {SCHEMA} {TEMPLATE_SCHEMA} {AGENT_SCHEMA} "
                    f"{ROOM_MEMBERS_SCHEMA} {ROOM_ATTACHMENTS_SCHEMA} {PROJECT_RECOVERY_UPGRADE} "
                    f"{ROOM_BRANCH_UPGRADE} {AGENT_DELETION_UPGRADE} {APPEARANCE_UPGRADE} "
                    f"PRAGMA application_id = {APPLICATION_ID}; "
                    f"PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
                )
            elif owner == APPLICATION_ID and 1 <= version < SCHEMA_VERSION:
                template_upgrade = TEMPLATE_SCHEMA if version == 1 else ""
                agent_upgrade = AGENT_SCHEMA if version <= 2 else ""
                member_upgrade = ROOM_MEMBERS_SCHEMA if version <= 3 else ""
                attachment_upgrade = ROOM_ATTACHMENTS_SCHEMA if version <= 4 else ""
                recovery_upgrade = PROJECT_RECOVERY_UPGRADE if version <= 5 else ""
                branch_upgrade = ROOM_BRANCH_UPGRADE if version <= 6 else ""
                deletion_upgrade = AGENT_DELETION_UPGRADE if version <= 7 else ""
                db.executescript(
                    f"BEGIN IMMEDIATE; {template_upgrade} {agent_upgrade} {member_upgrade} "
                    f"{attachment_upgrade} {recovery_upgrade} {branch_upgrade} "
                    f"{deletion_upgrade} {APPEARANCE_UPGRADE} "
                    f"PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
                )
            elif (owner, version) != (APPLICATION_ID, SCHEMA_VERSION):
                raise ValueError("Project 数据库版本不兼容")
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            yield db


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[None]:
    """提交一个完整的管理操作，失败时回滚。"""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def once(
    db: sqlite3.Connection,
    principal: str,
    action: str,
    request_id: str,
    arguments: dict,
    create: Callable[[], dict],
) -> Write:
    """在同一事务内保存一次创建结果及其幂等回执。"""
    key = principal, action, request_id
    payload = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    with transaction(db):
        previous = db.execute(
            "SELECT arguments, result FROM requests WHERE "
            "(principal, action, request_id) = (?, ?, ?)",
            key,
        ).fetchone()
        if previous is not None:
            if previous["arguments"] != payload:
                raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于不同输入")
            return Write(json.loads(previous["result"]), False)
        value = create()
        db.execute(
            "INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
            (*key, payload, json.dumps(value, ensure_ascii=False)),
        )
        return Write(value, True)
