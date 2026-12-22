"""Agent 模板的 Scheme 动作及只读模型端点选项。"""

from inspect import signature
from pathlib import Path

from agentconf import AgentsConfig
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient

from .storage import SubjectError, Write
from .template_models import is_endpoint_name
from .template_store import Templates
from .validation import page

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


async def model_endpoint_names(
    caller: KernelClient, target: str, arguments: dict, api_formats: list[str] | None
) -> dict:
    """通过受信目录取得当前实例的可选 LLM 端点，保持模板接口兼容。"""
    if not isinstance(arguments, dict) or arguments.keys() - {"cursor"}:
        raise SubjectError("INVALID_ARGUMENT", "端点目录的分页参数无效")
    query = arguments if api_formats is None else {**arguments, "api_formats": api_formats}
    try:
        handle = await caller.open(target, actions=["model_endpoint_names"])
        try:
            page = await caller.call(handle, "model_endpoint_names", query)
        finally:
            await caller.close(handle)
    except (OSError, RemoteError) as exc:
        if isinstance(exc, RemoteError) and exc.code in {"INVALID_ARGUMENT", "MIGRATION_REQUIRED"}:
            raise SubjectError(exc.code, "Agentconf 端点目录暂不可用") from exc
        raise SubjectError("PROVIDER_UNAVAILABLE", "Agentconf 端点目录暂不可用") from exc
    try:
        items, cursor = page["items"], page["next_cursor"]
        if not isinstance(items, list) or (cursor is not None and not isinstance(cursor, str)):
            raise ValueError("目录分页格式无效")
        names = [item["name"] for item in items]
        if any(not isinstance(name, str) for name in names):
            raise ValueError("目录端点名称无效")
        return {"items": names, "next_cursor": cursor}
    except (KeyError, TypeError, ValueError) as exc:
        raise SubjectError("PROVIDER_UNAVAILABLE", "Agentconf 端点目录格式无效") from exc


class TemplateProtocol:
    """供实例管理 Scheme 和 Subject 浏览器入口复用。"""

    def __init__(
        self, templates: Templates, agentconf_db: Path | None, api_formats: list[str] | None = None
    ) -> None:
        self._agentconf_db = agentconf_db
        self._api_formats = frozenset(api_formats or ())
        actions = {
            "template_list": templates.list,
            "template_get": templates.get,
            "template_revisions": templates.revisions,
            "template_members": templates.members,
            "template_create": templates.create,
            "template_update": templates.update,
            "template_archive": templates.archive,
            "template_endpoints": self.endpoints,
        }
        self._handlers = {action: (call, signature(call)) for action, call in actions.items()}

    def endpoints(self, *, cursor: str | None = None) -> dict:
        """分页返回部署中 LLM 端点的名字。"""
        if cursor is not None and (not isinstance(cursor, str) or not is_endpoint_name(cursor)):
            raise SubjectError("INVALID_ARGUMENT", "端点目录的分页参数无效")
        after = cursor or ""
        try:
            with AgentsConfig(self._agentconf_db, read_only=True) as client:
                names = sorted(
                    {
                        item.name
                        for item in client.list_model_endpoints(model_type="llm")
                        if item.name > after
                        and is_endpoint_name(item.name)
                        and (not self._api_formats or item.api_format in self._api_formats)
                    }
                )
        except Exception as exc:
            raise SubjectError("PROVIDER_UNAVAILABLE", "无法读取 Agentconf 模型端点") from exc
        result = page([{"name": name} for name in names], 64, "name")
        return {
            "items": [item["name"] for item in result["items"]],
            "next_cursor": result["next_cursor"],
        }

    def invoke(self, principal: str, action: str, arguments: dict) -> dict | Write:
        """核对动作输入后调用模板存储或端点适配器。"""
        if not isinstance(arguments, dict) or action not in self._handlers:
            raise SubjectError("INVALID_ARGUMENT", "模板动作或参数无效")
        call, parameters = self._handlers[action]
        if action == "template_member_options":
            raise SubjectError("PROVIDER_UNAVAILABLE", "能力目录暂不可用")
        positional = (principal,) if action == "template_create" else ()
        try:
            parameters.bind(*positional, **arguments)
        except TypeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "模板动作的参数不完整或多余") from exc
        return call(*positional, **arguments)
