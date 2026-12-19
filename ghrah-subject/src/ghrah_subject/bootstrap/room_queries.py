"""同一数据库连接上的 Room 查询与门面装配。"""

import sqlite3
from dataclasses import dataclass

from ..adapters.persistence.room_reader import SQLiteRoomReader
from ..routing.dispatch import Dispatcher
from ..routing.facades.project_agents import ProjectAgentFacade
from ..routing.facades.room_directory import RoomDirectoryFacade
from ..routing.facades.room_members import RoomMemberFacade
from ..routing.facades.templates import TemplateFacade
from ..service.room_directory.queries import RoomDirectoryQueries
from ..service.room_members.queries import RoomMemberQueries


@dataclass(frozen=True, slots=True)
class RoomQueries:
    directory: RoomDirectoryQueries
    members: RoomMemberQueries

    def bindings(self, agent_enabled: bool) -> dict[type, object | None]:
        """目录独立可用，成员页沿用项目 Agent 控制条件。"""
        return {
            RoomDirectoryFacade: RoomDirectoryFacade(self.directory),
            RoomMemberFacade: RoomMemberFacade(self.members) if agent_enabled else None,
        }


def room_queries(db: sqlite3.Connection) -> RoomQueries:
    """让门面和过渡期的内部读取共用一个只读适配器。"""
    reader = SQLiteRoomReader(db)
    return RoomQueries(RoomDirectoryQueries(reader), RoomMemberQueries(reader))


def directory_dispatcher(directory: RoomDirectoryQueries) -> Dispatcher:
    """独立的项目目录宿主不提供模板和 Agent 管理动作。"""
    return Dispatcher(
        {
            TemplateFacade: None,
            ProjectAgentFacade: None,
            RoomDirectoryFacade: RoomDirectoryFacade(directory),
            RoomMemberFacade: None,
        }
    )
