"""模板入口声明与尚未迁移的三个写命令。"""

from inspect import signature

from .storage import SubjectError, Write
from .template_store import Templates

CONTRACT = "ghrah.agent-templates/v1"
RESOURCE = "agent-templates"
ACTIONS = (
    "template_list",
    "template_get",
    "template_revisions",
    "template_members",
    "template_create",
    "template_update",
    "template_archive",
    "template_endpoints",
    "template_member_options",
)
HTTP_ROOT = "/api/subject/agent-templates"


def template_route_path(action: str) -> str:
    """返回模板动作对应的浏览器 POST 路由。"""
    return f"{HTTP_ROOT}/{action.removeprefix('template_').replace('_', '-')}"


class TemplateProtocol:
    """仅保留原模板写入实现。"""

    def __init__(self, templates: Templates) -> None:
        actions = {
            "template_create": templates.create,
            "template_update": templates.update,
            "template_archive": templates.archive,
        }
        self._handlers = {action: (call, signature(call)) for action, call in actions.items()}

    @property
    def actions(self) -> frozenset[str]:
        """实际绑定的命令，用于启动校验。"""
        return frozenset(self._handlers)

    def invoke(self, principal: str, action: str, arguments: dict) -> Write:
        """核对命令参数并在写入时沿用原主体。"""
        if not isinstance(arguments, dict) or action not in self._handlers:
            raise SubjectError("INVALID_ARGUMENT", "模板动作或参数无效")
        call, parameters = self._handlers[action]
        positional = (principal,) if action == "template_create" else ()
        try:
            parameters.bind(*positional, **arguments)
        except TypeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "模板动作的参数不完整或多余") from exc
        return call(*positional, **arguments)
