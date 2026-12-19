"""独立模板入口与项目浏览器共用的协议声明。"""

from .routing.actions import Action

CONTRACT = "ghrah.agent-templates/v1"
RESOURCE = "agent-templates"
ACTIONS = (
    Action.LIST.value,
    Action.GET.value,
    Action.REVISIONS.value,
    Action.MEMBERS.value,
    Action.CREATE.value,
    Action.UPDATE.value,
    Action.ARCHIVE.value,
    Action.ENDPOINTS.value,
    Action.MEMBER_OPTIONS.value,
)
HTTP_ROOT = "/api/subject/agent-templates"


def template_route_path(action: str) -> str:
    """返回模板动作对应的浏览器 POST 路由。"""
    return f"{HTTP_ROOT}/{action.removeprefix('template_').replace('_', '-')}"
