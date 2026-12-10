# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""由实例独占持有的普通服务开机策略。"""

import logging
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .instance_lock import instance_lock
from .manifest import Distribution, _ordered

DATABASE = "service-policy.sqlite3"
SCHEMA = 1
Identity = tuple[str, str, str]
logger = logging.getLogger(__name__)


class BootPolicy:
    """合并发行版默认值与身份匹配的显式覆盖。"""

    def __init__(
        self,
        distribution: Distribution,
        records: dict[Identity, bool],
        db: sqlite3.Connection | None,
    ) -> None:
        self._db = db
        self._defaults = set(distribution.initial)
        self._names = distribution.names
        self._required = tuple(
            key
            for key in (
                distribution.names,
                distribution.project_agents.subject if distribution.project_agents else None,
            )
            if key is not None
        )
        self._identities: dict[str, Identity] = {
            key: (key, *service.definition)
            for key, service in distribution.services.items()
            if service.definition is not None
            and key
            != (distribution.project_agents.template if distribution.project_agents else None)
        }
        self._dependencies = {
            key: distribution.services[key].dependencies for key in self._identities
        }
        self._overrides = {
            key: records[identity]
            for key, identity in self._identities.items()
            if identity in records
        }
        for key, component, definition in sorted(records.keys() - set(self._identities.values())):
            logger.warning(
                "忽略开机覆盖，发行版中无匹配服务身份：%s (%s/%s)", key, component, definition
            )
        self.initial = self._effective(self._overrides)

    def _effective(self, overrides: dict[str, bool]) -> tuple[str, ...]:
        enabled = (self._defaults - overrides.keys()) | {
            key for key, active in overrides.items() if active
        }
        for key in self._required:
            if key not in enabled:
                raise ValueError(f"{key} 是必需的引导服务，须在开机集合中")
        order = _ordered(tuple(sorted(enabled)), self._dependencies)
        names = self._names
        # 命名根由发行版保证无硬依赖，仍须先于一切普通服务启动。
        if names is not None:
            return (names, *(key for key in order if key != names))
        return order

    def status(self, key: str) -> tuple[bool, str]:
        """返回当前保存的开机选择与来源。"""
        if key in self._overrides:
            return self._overrides[key], "override"
        return key in self._defaults, "manifest"

    def set_enabled(self, key: str, enabled: bool) -> bool:
        """核验候选开机图，在提交成功之后发布新的策略。"""
        if self._db is None:
            raise ValueError("当前实例没有可写的开机策略库")
        if key not in self._identities:
            raise ValueError(f"未知普通服务：{key}")
        if self._overrides.get(key) is enabled:
            return False
        overrides = self._overrides | {key: enabled}
        initial = self._effective(overrides)
        try:
            with self._db:
                self._db.execute(
                    "INSERT INTO boot_policy VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (service, component, definition) "
                    "DO UPDATE SET enabled = excluded.enabled",
                    (*self._identities[key], int(enabled)),
                )
        except sqlite3.Error as exc:
            raise ValueError(f"无法提交开机策略：{exc}") from exc
        self._overrides = overrides
        self.initial = initial
        return True


def _read(db: sqlite3.Connection) -> dict[Identity, bool]:
    if db.execute("PRAGMA user_version").fetchone() != (SCHEMA,):
        raise ValueError(f"开机策略库需要 Schema {SCHEMA}")
    return {
        (service, component, definition): bool(enabled)
        for service, component, definition, enabled in db.execute(
            "SELECT service, component, definition, enabled FROM boot_policy"
        )
    }


def _exists(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        if not path.is_symlink():
            return False
        raise
    return True


def preflight(distribution: Distribution) -> None:
    """只读检查候选代的有效开机图，空实例不建库。"""
    if os.name == "nt" and distribution.project_agents is not None:
        raise ValueError("Windows 安装代尚未接通 Project Agent 控制通道")
    if distribution.policy_dir is None:
        return
    path = distribution.policy_dir / DATABASE
    try:
        if _exists(path):
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                BootPolicy(distribution, _read(db), None)
        else:
            BootPolicy(distribution, {}, None)
    except sqlite3.Error as exc:
        raise ValueError(f"无法读取开机策略库 {path}：{exc}") from exc


@contextmanager
def open_policy(distribution: Distribution) -> Iterator[BootPolicy]:
    """在运行期间持有实例锁，SQLite 连接为唯一策略写者。"""
    directory = distribution.policy_dir
    if directory is None:
        raise ValueError("正式启动需要实例的开机策略目录")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / DATABASE
    with instance_lock(directory / "service-policy.lock", f"开机策略目录已有运行实例：{directory}"):
        exists = _exists(path)
        with closing(sqlite3.connect(path)) as db:
            if not exists:
                with db:
                    db.execute("BEGIN")
                    db.execute(
                        "CREATE TABLE boot_policy (service TEXT NOT NULL, component TEXT NOT NULL, "
                        "definition TEXT NOT NULL, enabled INTEGER NOT NULL "
                        "CHECK (enabled IN (0, 1)), "
                        "PRIMARY KEY (service, component, definition)) STRICT"
                    )
                    db.execute(f"PRAGMA user_version = {SCHEMA}")
            db.execute("PRAGMA synchronous = FULL")
            yield BootPolicy(distribution, _read(db), db)
