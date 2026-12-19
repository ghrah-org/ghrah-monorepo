"""两个 Scheme 共享同一份显式路由。绑定前保留序列，避免覆盖重名动作。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..entity import template_dto as dto
from ..entity.common import CallContext
from ..entity.project_agents import ProjectAgentCreateInputDTO, ProjectAgentCreateOutputDTO
from .actions import Action
from .facades.project_agents import ProjectAgentFacade
from .facades.templates import TemplateFacade


@dataclass(frozen=True, slots=True)
class RouteSpec[Facade, Input, Output]:
    action: Action
    input: type[Input]
    output: type[Output]
    handler: Callable[[Facade, CallContext, Input], Awaitable[Output]]


ROUTES = (
    RouteSpec(
        Action.LIST, dto.TemplateListInputDTO, dto.TemplateListOutputDTO, TemplateFacade.list
    ),
    RouteSpec(Action.GET, dto.TemplateGetInputDTO, dto.TemplateGetOutputDTO, TemplateFacade.get),
    RouteSpec(
        Action.REVISIONS,
        dto.TemplateRevisionsInputDTO,
        dto.TemplateRevisionsOutputDTO,
        TemplateFacade.revisions,
    ),
    RouteSpec(
        Action.MEMBERS,
        dto.TemplateMembersInputDTO,
        dto.TemplateMembersOutputDTO,
        TemplateFacade.members,
    ),
    RouteSpec(
        Action.ENDPOINTS,
        dto.TemplateEndpointsInputDTO,
        dto.TemplateEndpointsOutputDTO,
        TemplateFacade.endpoints,
    ),
    RouteSpec(
        Action.MEMBER_OPTIONS,
        dto.TemplateMemberOptionsInputDTO,
        dto.TemplateMemberOptionsOutputDTO,
        TemplateFacade.member_options,
    ),
    RouteSpec(
        Action.CREATE,
        dto.TemplateCreateInputDTO,
        dto.TemplateCreateOutputDTO,
        TemplateFacade.create,
    ),
    RouteSpec(
        Action.UPDATE,
        dto.TemplateUpdateInputDTO,
        dto.TemplateUpdateOutputDTO,
        TemplateFacade.update,
    ),
    RouteSpec(
        Action.ARCHIVE,
        dto.TemplateArchiveInputDTO,
        dto.TemplateArchiveOutputDTO,
        TemplateFacade.archive,
    ),
    RouteSpec(
        Action.PROJECT_AGENT_CREATE,
        ProjectAgentCreateInputDTO,
        ProjectAgentCreateOutputDTO,
        ProjectAgentFacade.create,
    ),
)
