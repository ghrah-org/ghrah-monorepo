"""把 Room 查询和写入分别装配到唯一门面。"""

import sqlite3
from pathlib import Path
from time import monotonic
from uuid import uuid4

from ghrah_kernel.kernel_client import KernelClient

from ..adapters.kernel.agent_management import KernelAgentManagement
from ..adapters.kernel.room_dispatch import KernelRoomMessages
from ..adapters.kernel.room_history import KernelTranscriptReader
from ..adapters.persistence.attachments import SQLiteAttachmentWriter
from ..adapters.persistence.member_writer import SQLiteMemberWriter
from ..adapters.persistence.room_dispatch import SQLiteDispatchWriter
from ..adapters.persistence.room_writer import SQLiteRoomWriter
from ..adapters.temporary_uploads import TemporaryUpload
from ..routing.dispatch import Dispatcher
from ..routing.facades.project_agents import ProjectAgentFacade
from ..routing.facades.room_attachments import RoomAttachmentFacade
from ..routing.facades.room_chat import RoomChatFacade
from ..routing.facades.room_directory import RoomDirectoryFacade
from ..routing.facades.room_history import RoomHistoryFacade
from ..routing.facades.room_members import RoomMemberFacade
from ..routing.facades.templates import TemplateFacade
from ..service.room_attachments.commands import RoomAttachmentCommands
from ..service.room_directory.commands import RoomDirectoryCommands
from ..service.room_dispatch.chat import RoomChatCommands
from ..service.room_dispatch.commands import RoomDispatchCommands
from ..service.room_history.queries import RoomHistoryQueries
from ..service.room_members.commands import RoomMemberCommands
from ..service.room_members.ports import MemberBranches
from .room_queries import RoomQueries, room_queries


def dispatch_commands(db: sqlite3.Connection) -> RoomDispatchCommands:
    """轮次确认沿用受信发送回执的主库事务。"""
    return RoomDispatchCommands(SQLiteDispatchWriter(db))


def room_commands(db: sqlite3.Connection) -> RoomDirectoryCommands:
    """命令只在首次受理时分配室标识。"""
    return RoomDirectoryCommands(SQLiteRoomWriter(db), lambda: uuid4().hex)


def member_commands(db: sqlite3.Connection, branches: MemberBranches) -> RoomMemberCommands:
    """为成员服务注入原库写端口和两个分支核定入口。"""
    return RoomMemberCommands(SQLiteMemberWriter(db), branches)


def attachment_commands(db: sqlite3.Connection, directory: Path) -> RoomAttachmentCommands:
    """临时流只由当前宿主拥有，首次开始时再创建文件。"""
    return RoomAttachmentCommands(
        SQLiteAttachmentWriter(db),
        lambda: TemporaryUpload.open(directory),
        monotonic,
        lambda: uuid4().hex,
    )


def room_bindings(
    db: sqlite3.Connection,
    agent_channel: tuple[KernelClient, str] | None = None,
    queries: RoomQueries | None = None,
    uploads: RoomAttachmentCommands | None = None,
    *,
    attachments_enabled: bool = False,
    human_input_enabled: bool = False,
) -> dict[type, object | None]:
    """目录独立可用，成员页沿用项目 Agent 控制条件。"""
    reads = queries or room_queries(db)
    return {
        RoomChatFacade: RoomChatFacade(
            RoomChatCommands(
                dispatch_commands(db),
                reads.origins.reader,
                reads.members,
                KernelRoomMessages(agent_channel[0]),
                human_input_enabled,
            )
        )
        if agent_channel
        else None,
        RoomHistoryFacade: RoomHistoryFacade(
            RoomHistoryQueries(
                reads.origins,
                KernelTranscriptReader(agent_channel[0]),
                attachments_enabled,
                human_input_enabled,
            )
        )
        if agent_channel
        else None,
        RoomAttachmentFacade: RoomAttachmentFacade(reads.attachments, uploads) if uploads else None,
        RoomDirectoryFacade: RoomDirectoryFacade(reads.directory, room_commands(db)),
        RoomMemberFacade: RoomMemberFacade(
            reads.members, member_commands(db, KernelAgentManagement(*agent_channel))
        )
        if agent_channel
        else None,
    }


def directory_dispatcher(
    db: sqlite3.Connection, queries: RoomQueries, uploads: RoomAttachmentCommands
) -> Dispatcher:
    """独立的项目目录宿主不提供模板和 Agent 管理动作。"""
    return Dispatcher(
        {
            TemplateFacade: None,
            ProjectAgentFacade: None,
            **room_bindings(db, queries=queries, uploads=uploads),
        }
    )
