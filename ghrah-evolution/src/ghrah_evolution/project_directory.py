# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""从 Subject 权威库只读枚举项目，提供轨迹目录所需的最小记录形状。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

__all__ = ["SqliteProjectDirectory"]


class SqliteProjectDirectory:
    """从 Subject 权威库只读枚举项目，提供目录所需的最小记录形状。"""

    def __init__(self, path: Path) -> None:
        """记录 Subject 数据库路径。"""
        self._path = path

    async def list(self, *, archived: bool = False) -> list[Any]:
        """列出未删除项目；归档项目仅在调用者明确要求时包含。"""
        if not self._path.is_file():
            return []
        source = self._path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(source, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                "SELECT project_id, name, project_root_locator, archived_at, deleted_at, "
                "status FROM subject_projects WHERE deleted_at IS NULL "
                "ORDER BY project_id"
            ).fetchall()
        finally:
            connection.close()
        return [
            SimpleNamespace(
                project_id=str(row["project_id"]),
                name=str(row["name"]),
                project_root_locator=str(row["project_root_locator"] or ""),
            )
            for row in rows
            if row["status"] != "deleted"
            and row["archived_at"] is None
            and (archived or row["status"] != "archived")
        ]
