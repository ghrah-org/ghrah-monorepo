# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""由 Init 持有的 Project Agent 持久运行意图。"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


class AgentIntents:
    """保存期望运行的 Agent。其他 Agent 默认期望停止。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        db.execute("PRAGMA synchronous = FULL")
        db.execute(
            "CREATE TABLE IF NOT EXISTS running "
            "(agent_id TEXT PRIMARY KEY, project_id TEXT NOT NULL)"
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
    with closing(
        sqlite3.connect(data_dir / "project-agent-desired.sqlite3", autocommit=True)
    ) as db:
        yield AgentIntents(db)
