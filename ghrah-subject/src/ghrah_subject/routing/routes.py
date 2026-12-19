"""两个 Scheme 共享同一份显式路由。绑定前保留序列，避免覆盖重名动作。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..entity import room_attachments as attachments
from ..entity import room_dispatch as chat
from ..entity import template_dto as dto
from ..entity.common import CallContext
from ..entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO
from ..entity.room_directory import (
    RoomArchiveInputDTO,
    RoomArchiveOutputDTO,
    RoomCreateInputDTO,
    RoomCreateOutputDTO,
    RoomGetInputDTO,
    RoomGetOutputDTO,
    RoomListInputDTO,
    RoomListOutputDTO,
    RoomRestoreInputDTO,
    RoomRestoreOutputDTO,
    RoomUpdateInputDTO,
    RoomUpdateOutputDTO,
)
from ..entity.room_history import RoomChatReadInputDTO, RoomChatReadOutputDTO
from ..entity.room_members import (
    RoomMemberAddInputDTO,
    RoomMemberAddOutputDTO,
    RoomMemberListInputDTO,
    RoomMemberListOutputDTO,
    RoomMemberRemoveInputDTO,
    RoomMemberRemoveOutputDTO,
    RoomMemberSetDefaultBranchInputDTO,
    RoomMemberSetDefaultBranchOutputDTO,
)
from ..serialization import strict_decode
from .actions import Action
from .facades.project_agents import ProjectAgentFacade
from .facades.room_attachments import RoomAttachmentFacade
from .facades.room_chat import RoomChatFacade
from .facades.room_directory import RoomDirectoryFacade
from .facades.room_history import RoomHistoryFacade
from .facades.room_members import RoomMemberFacade
from .facades.templates import TemplateFacade
from .template_models import decode as decode_template


@dataclass(frozen=True, slots=True)
class RouteSpec[Facade, Input, Output]:
    action: Action
    input: type[Input]
    output: type[Output]
    facade: type[Facade]
    handler: Callable[[Facade, CallContext, Input], Awaitable[Output]]
    decoder: Callable[[type[Input], dict], Input] = strict_decode


_TEMPLATES = (
    RouteSpec(
        Action.LIST,
        dto.TemplateListInputDTO,
        dto.TemplateListOutputDTO,
        TemplateFacade,
        TemplateFacade.list,
    ),
    RouteSpec(
        Action.GET,
        dto.TemplateGetInputDTO,
        dto.TemplateGetOutputDTO,
        TemplateFacade,
        TemplateFacade.get,
    ),
    RouteSpec(
        Action.REVISIONS,
        dto.TemplateRevisionsInputDTO,
        dto.TemplateRevisionsOutputDTO,
        TemplateFacade,
        TemplateFacade.revisions,
    ),
    RouteSpec(
        Action.MEMBERS,
        dto.TemplateMembersInputDTO,
        dto.TemplateMembersOutputDTO,
        TemplateFacade,
        TemplateFacade.members,
    ),
    RouteSpec(
        Action.ENDPOINTS,
        dto.TemplateEndpointsInputDTO,
        dto.TemplateEndpointsOutputDTO,
        TemplateFacade,
        TemplateFacade.endpoints,
    ),
    RouteSpec(
        Action.MEMBER_OPTIONS,
        dto.TemplateMemberOptionsInputDTO,
        dto.TemplateMemberOptionsOutputDTO,
        TemplateFacade,
        TemplateFacade.member_options,
    ),
    RouteSpec(
        Action.CREATE,
        dto.TemplateCreateInputDTO,
        dto.TemplateCreateOutputDTO,
        TemplateFacade,
        TemplateFacade.create,
        decode_template,
    ),
    RouteSpec(
        Action.UPDATE,
        dto.TemplateUpdateInputDTO,
        dto.TemplateUpdateOutputDTO,
        TemplateFacade,
        TemplateFacade.update,
        decode_template,
    ),
    RouteSpec(
        Action.ARCHIVE,
        dto.TemplateArchiveInputDTO,
        dto.TemplateArchiveOutputDTO,
        TemplateFacade,
        TemplateFacade.archive,
    ),
)

_PROJECT_AGENTS = (
    RouteSpec(
        Action.PROJECT_AGENT_CREATE,
        ProjectAgentCreateInputDTO,
        ProjectAgentCreateOutputDTO,
        ProjectAgentFacade,
        ProjectAgentFacade.create,
    ),
)


_ROOM_DIRECTORY = (
    RouteSpec(
        Action.ROOM_LIST,
        RoomListInputDTO,
        RoomListOutputDTO,
        RoomDirectoryFacade,
        RoomDirectoryFacade.list,
    ),
    RouteSpec(
        Action.ROOM_GET,
        RoomGetInputDTO,
        RoomGetOutputDTO,
        RoomDirectoryFacade,
        RoomDirectoryFacade.get,
    ),
    RouteSpec(
        Action.ROOM_CREATE,
        RoomCreateInputDTO,
        RoomCreateOutputDTO,
        RoomDirectoryFacade,
        RoomDirectoryFacade.create,
    ),
    RouteSpec(
        Action.ROOM_UPDATE,
        RoomUpdateInputDTO,
        RoomUpdateOutputDTO,
        RoomDirectoryFacade,
        RoomDirectoryFacade.update,
    ),
    RouteSpec(
        Action.ROOM_ARCHIVE,
        RoomArchiveInputDTO,
        RoomArchiveOutputDTO,
        RoomDirectoryFacade,
        RoomDirectoryFacade.archive,
    ),
    RouteSpec(
        Action.ROOM_RESTORE,
        RoomRestoreInputDTO,
        RoomRestoreOutputDTO,
        RoomDirectoryFacade,
        RoomDirectoryFacade.restore,
    ),
)

_ROOM_MEMBERS = (
    RouteSpec(
        Action.ROOM_MEMBER_LIST,
        RoomMemberListInputDTO,
        RoomMemberListOutputDTO,
        RoomMemberFacade,
        RoomMemberFacade.list,
    ),
    RouteSpec(
        Action.ROOM_MEMBER_ADD,
        RoomMemberAddInputDTO,
        RoomMemberAddOutputDTO,
        RoomMemberFacade,
        RoomMemberFacade.add,
    ),
    RouteSpec(
        Action.ROOM_MEMBER_REMOVE,
        RoomMemberRemoveInputDTO,
        RoomMemberRemoveOutputDTO,
        RoomMemberFacade,
        RoomMemberFacade.remove,
    ),
    RouteSpec(
        Action.ROOM_MEMBER_SET_DEFAULT_BRANCH,
        RoomMemberSetDefaultBranchInputDTO,
        RoomMemberSetDefaultBranchOutputDTO,
        RoomMemberFacade,
        RoomMemberFacade.set_default_branch,
    ),
)

_ROOM_ATTACHMENTS = (
    RouteSpec(
        Action.ROOM_ATTACHMENT_READ,
        attachments.RoomAttachmentReadInputDTO,
        attachments.RoomAttachmentReadOutputDTO,
        RoomAttachmentFacade,
        RoomAttachmentFacade.read,
    ),
    RouteSpec(
        Action.ROOM_ATTACHMENT_RESERVE,
        attachments.RoomAttachmentReserveInputDTO,
        attachments.RoomAttachmentReserveOutputDTO,
        RoomAttachmentFacade,
        RoomAttachmentFacade.reserve,
    ),
    RouteSpec(
        Action.ROOM_ATTACHMENT_BEGIN,
        attachments.RoomAttachmentBeginInputDTO,
        attachments.RoomAttachmentBeginOutputDTO,
        RoomAttachmentFacade,
        RoomAttachmentFacade.begin,
    ),
    RouteSpec(
        Action.ROOM_ATTACHMENT_APPEND,
        attachments.RoomAttachmentAppendInputDTO,
        attachments.RoomAttachmentAppendOutputDTO,
        RoomAttachmentFacade,
        RoomAttachmentFacade.append,
    ),
    RouteSpec(
        Action.ROOM_ATTACHMENT_FINISH,
        attachments.RoomAttachmentFinishInputDTO,
        attachments.RoomAttachmentFinishOutputDTO,
        RoomAttachmentFacade,
        RoomAttachmentFacade.finish,
    ),
    RouteSpec(
        Action.ROOM_ATTACHMENT_ABORT,
        attachments.RoomAttachmentAbortInputDTO,
        attachments.RoomAttachmentAbortOutputDTO,
        RoomAttachmentFacade,
        RoomAttachmentFacade.abort,
    ),
)

_ROOM_HISTORY = (
    RouteSpec(
        Action.ROOM_CHAT_READ,
        RoomChatReadInputDTO,
        RoomChatReadOutputDTO,
        RoomHistoryFacade,
        RoomHistoryFacade.read,
    ),
)

_ROOM_CHAT = (
    RouteSpec(
        Action.ROOM_CHAT_SEND,
        chat.RoomChatSendInputDTO,
        chat.RoomChatSendOutputDTO,
        RoomChatFacade,
        RoomChatFacade.send,
    ),
    RouteSpec(
        Action.ROOM_HUMAN_INPUT_RESPOND,
        chat.RoomHumanInputRespondInputDTO,
        chat.RoomHumanInputRespondOutputDTO,
        RoomChatFacade,
        RoomChatFacade.respond,
    ),
    RouteSpec(
        Action.ROOM_CHAT_ARCHIVE_HISTORY,
        chat.RoomChatArchiveInputDTO,
        chat.RoomChatArchiveOutputDTO,
        RoomChatFacade,
        RoomChatFacade.archive_history,
    ),
)

ROUTES = (
    *_TEMPLATES,
    *_PROJECT_AGENTS,
    *_ROOM_DIRECTORY,
    *_ROOM_MEMBERS,
    *_ROOM_ATTACHMENTS,
    *_ROOM_HISTORY,
    *_ROOM_CHAT,
)
