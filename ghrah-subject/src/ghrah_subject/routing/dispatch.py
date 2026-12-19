"""严格解码公开输入，将命令的写入证据与业务回包分离。"""

from dataclasses import is_dataclass
from inspect import iscoroutinefunction, signature
from types import MappingProxyType
from typing import get_type_hints

from ..entity.common import CallContext, SubjectError
from ..entity.project_agents import ProjectAgentCreateOutputDTO
from ..entity.template_config import TemplateWrite
from .actions import Action
from .facades.project_agents import ProjectAgentFacade
from .facades.templates import TemplateFacade
from .routes import ROUTES, RouteSpec
from .template_models import _adapter, decode, encode


def index_routes(routes: tuple[RouteSpec, ...]) -> MappingProxyType:
    """校验显式门面与独立输入输出类型，禁止重复、遗漏和同名覆盖。"""
    seen = set()
    for route in routes:
        if not isinstance(route.action, Action) or route.action in seen:
            raise ValueError(f"未知或重复动作 {route.action}")
        seen.add(route.action)
        if not all(isinstance(t, type) and is_dataclass(t) for t in (route.input, route.output)):
            raise ValueError(f"{route.action} 缺少类型化输入输出")
        if not iscoroutinefunction(route.handler) or route not in ROUTES:
            raise ValueError(f"{route.action} 未绑定对应的门面")
        hints = get_type_hints(route.handler)
        params = tuple(signature(route.handler).parameters.values())
        if (
            len(params) != 3
            or any(p.kind != p.POSITIONAL_OR_KEYWORD or p.default != p.empty for p in params)
            or tuple(hints.get(p.name) for p in params[1:]) != (CallContext, route.input)
            or hints.get("return") is not route.output
        ):
            raise ValueError(f"{route.action} 门面或 DTO 签名不符")
        _adapter(route.input)
    if missing := set(Action) - seen:
        raise ValueError(f"缺少动作 {sorted(missing)}")
    return MappingProxyType({row.action.value: row for row in routes})


class Dispatcher:
    """每个动作只绑定一次。未知动作和错误请求不转交旧实现。"""

    def __init__(
        self,
        facade: TemplateFacade | None,
        routes: tuple[RouteSpec, ...] = ROUTES,
        *,
        project_agents: ProjectAgentFacade | None = None,
    ) -> None:
        self.routes = index_routes(routes)
        self._facade = facade
        self._project_agents = project_agents

    async def invoke(
        self, ctx: CallContext, action: str, arguments: dict
    ) -> dict | TemplateWrite | ProjectAgentCreateOutputDTO:
        """递归拒绝额外字段和宽松类型转换。"""
        route = self.routes.get(action)
        if route is None:
            raise SubjectError("INVALID_ARGUMENT", "未知动作")
        facade = (
            self._project_agents if route.action == Action.PROJECT_AGENT_CREATE else self._facade
        )
        if facade is None:
            raise SubjectError("ACCESS_DENIED", "动作未启用")
        request = decode(route.input, arguments)
        result = await route.handler(facade, ctx, request)
        if type(result) is not route.output:
            raise TypeError(f"{action} 门面返回类型不符")
        return (
            result
            if isinstance(result, (TemplateWrite, ProjectAgentCreateOutputDTO))
            else encode(result)
        )
