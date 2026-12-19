"""把 Room 查询和写入分别装配到唯一门面。"""

import sqlite3
from uuid import uuid4

from ..adapters.persistence.room_writer import SQLiteRoomWriter
from ..routing.dispatch import Dispatcher
from ..routing.facades.project_agents import ProjectAgentFacade
from ..routing.facades.room_directory import RoomDirectoryFacade
from ..routing.facades.room_members import RoomMemberFacade
from ..routing.facades.templates import TemplateFacade
from ..service.room_directory.commands import RoomDirectoryCommands
from ..service.room_directory.queries import RoomDirectoryQueries
from .room_queries import RoomQueries, room_queries


def room_commands(db: sqlite3.Connection) -> RoomDirectoryCommands:
    """命令只在首次受理时分配室标识。"""
    return RoomDirectoryCommands(SQLiteRoomWriter(db), lambda: uuid4().hex)


def room_bindings(
    db: sqlite3.Connection, agent_enabled: bool, queries: RoomQueries | None = None
) -> dict[type, object | None]:
    """目录独立可用，成员页沿用项目 Agent 控制条件。"""
    reads = queries or room_queries(db)
    return {
        RoomDirectoryFacade: RoomDirectoryFacade(reads.directory, room_commands(db)),
        RoomMemberFacade: RoomMemberFacade(reads.members) if agent_enabled else None,
    }


def directory_dispatcher(db: sqlite3.Connection, directory: RoomDirectoryQueries) -> Dispatcher:
    """独立的项目目录宿主不提供模板和 Agent 管理动作。"""
    return Dispatcher(
        {
            TemplateFacade: None,
            ProjectAgentFacade: None,
            RoomDirectoryFacade: RoomDirectoryFacade(directory, room_commands(db)),
            RoomMemberFacade: None,
        }
    )
