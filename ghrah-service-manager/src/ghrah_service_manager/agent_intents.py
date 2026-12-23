# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""由 Init 持有的 Project Agent 持久运行意图。"""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal

from .instance_lock import instance_lock

FILE = "project-agent-desired.sqlite3"
LOCK_FILE = "project-agent-desired.lock"
APPLICATION_ID = int.from_bytes(b"GHAI", "big")
VERSION = 1
_LEGACY = "CREATE TABLE running (agent_id TEXT PRIMARY KEY, project_id TEXT NOT NULL)"
_SCHEMA = "CREATE TABLE running (agent_id TEXT NOT NULL PRIMARY KEY, project_id TEXT NOT NULL)"


def resource_id(value: object) -> bool:
    """控制请求与持久化记录使用同一身份格式。"""
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _identify(db: sqlite3.Connection) -> Literal["empty", "legacy", "current"]:
    application = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    legacy = (application, version) == (0, 0)
    if not legacy and (application, version) != (APPLICATION_ID, VERSION):
        raise ValueError(f"运行意图库身份或版本不支持 ({application}, {version})")
    objects = db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type"
    ).fetchall()
    if legacy and not objects and db.execute("PRAGMA page_count").fetchone()[0] == 0:
        return "empty"
    # 仅接受本组件实际写出的定义，连同主键自动索引核对，拒绝额外触发器等对象。
    if objects != [
        ("index", "sqlite_autoindex_running_1", "running", None),
        ("table", "running", "running", _LEGACY if legacy else _SCHEMA),
    ]:
        raise ValueError("运行意图库结构不匹配")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("运行意图库完整性检查失败")
    for agent, project in db.execute("SELECT agent_id, project_id FROM running"):
        if not resource_id(agent) or not resource_id(project):
            raise ValueError("运行意图库中存在无效身份")
    return "legacy" if legacy else "current"


def _check(db: sqlite3.Connection) -> bool:
    try:
        kind = _identify(db)
    except sqlite3.Error as exc:
        raise ValueError(f"无法读取运行意图库，{exc}") from exc
    if kind == "legacy":
        raise ValueError("无版本运行意图库须确认来源后显式迁移，请使用 migrate_agent_intents")
    return kind == "empty"


def _existing_file(path: Path) -> bool:
    # 本组件一直使用回滚日志。SQLite 即使 mode=ro 也可能为 WAL 库新建共享文件。
    if path.is_symlink():
        raise ValueError("运行意图库不能是符号链接")
    try:
        with path.open("rb") as source:
            header = source.read(20)
    except FileNotFoundError:
        return False
    if header.startswith(b"SQLite format 3\0") and 2 in header[18:20]:
        raise ValueError("运行意图库不支持 WAL 格式")
    return True


def preflight_agent_intents(data_dir: Path) -> None:
    """只读核对已存在的意图库，首次安装不创建任何文件。"""
    path = data_dir / FILE
    if not _existing_file(path):
        return
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            _check(db)
    except sqlite3.Error as exc:
        raise ValueError(f"无法打开运行意图库 {path}") from exc


def resolve_data_dir(value: object, subject_dir: Path | None) -> Path:
    """在打开状态库之前确认预期位置，显式拒绝切到空目录。"""
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("Project Agent 管理服务须配置持久 data_dir")
    directory = Path(value).expanduser().resolve()
    if subject_dir is not None and directory != subject_dir and (subject_dir / FILE).exists():
        raise ValueError("存在旧位置的运行意图库，切换 Init 数据目录前须显式迁移")
    return directory


def protected_paths(data_dir: Path, subject_dir: Path) -> list[str]:
    """独立目录整根保护，共用数据盘时只保护 Init 的持久化文件。"""
    if data_dir != subject_dir:
        return [str(data_dir)]
    files = (LOCK_FILE, *(FILE + suffix for suffix in ("", "-journal", "-wal", "-shm")))
    return [str(data_dir / name) for name in files]


class AgentIntents:
    """保存期望运行的 Agent。其他 Agent 默认期望停止。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        initialize = _check(db)
        db.execute("PRAGMA synchronous = FULL")
        if initialize:
            db.executescript(
                f"BEGIN IMMEDIATE; {_SCHEMA}; PRAGMA application_id={APPLICATION_ID}; "
                f"PRAGMA user_version={VERSION}; COMMIT;"
            )

    def running(self) -> list[dict]:
        """读取待恢复的业务身份。"""
        return [
            {"project_id": project, "agent_id": agent}
            for project, agent in self._db.execute(
                "SELECT project_id, agent_id FROM running ORDER BY project_id, agent_id"
            )
        ]

    def is_running(self, identity: dict) -> bool:
        """读取指定 Project Agent 的运行意图并核对归属。"""
        if not resource_id(identity.get("agent_id")) or not resource_id(identity.get("project_id")):
            raise ValueError("Project Agent 身份无效")
        row = self._db.execute(
            "SELECT project_id FROM running WHERE agent_id = :agent_id", identity
        ).fetchone()
        if row is None:
            return False
        if row[0] != identity["project_id"]:
            raise ValueError("Agent 的运行意图属于其他 Project")
        return True

    def set_running(self, identity: dict, running: bool) -> bool:
        """在操作进程之前提交意图，重复提交返回无变更。"""
        if self.is_running(identity) == running:
            return False
        if running:
            self._db.execute(
                "INSERT INTO running (agent_id, project_id) VALUES (:agent_id, :project_id)",
                identity,
            )
        else:
            self._db.execute("DELETE FROM running WHERE agent_id = :agent_id", identity)
        return True


@contextmanager
def open_agent_intents(data_dir: Path) -> Iterator[AgentIntents]:
    """打开当前安装实例的 Init 状态库。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    with instance_lock(data_dir / LOCK_FILE, "Init 运行意图库目录已有运行实例"):
        _existing_file(data_dir / FILE)
        with closing(sqlite3.connect(data_dir / FILE, autocommit=True)) as db:
            yield AgentIntents(db)
