"""为 Project Scheme 装配项目目录的查询与命令。"""

from collections.abc import Callable
from typing import TYPE_CHECKING

from ..results import Write
from .access import project_queries
from .commands import ProjectCommands

if TYPE_CHECKING:
    import sqlite3


class Projects:
    """保留原有调用入口，直接绑定查询和命令的签名。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        from .sqlite import SQLiteProjectWriter

        self.queries = project_queries(db)
        commands = ProjectCommands(SQLiteProjectWriter(db))
        self.list = self.queries.list
        self.get = self.queries.get
        self.create = commands.create
        self.update = commands.update
        self.archive = commands.archive
        self.restore = commands.restore

    def handlers(self) -> dict[str, Callable[..., dict | Write]]:
        """提供项目目录动作与当前服务实例的绑定。"""
        return {
            "project_list": self.list,
            "project_create": self.create,
            "project_get": self.get,
            "project_update": self.update,
            "project_archive": self.archive,
            "project_restore": self.restore,
        }
