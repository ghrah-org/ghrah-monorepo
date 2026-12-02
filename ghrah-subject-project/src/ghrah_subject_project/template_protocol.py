"""Agent 模板的 Scheme 动作及只读模型端点选项。"""

from inspect import signature
from pathlib import Path

from agentconf import AgentsConfig

from .storage import SubjectError, Write
from .template_store import Templates
from .validation import text

CONTRACT = "ghrah.agent-templates/v1"
RESOURCE = "agent-templates"
ACTIONS = (
    "template_list",
    "template_get",
    "template_revisions",
    "template_create",
    "template_update",
    "template_archive",
    "template_endpoints",
)
HTTP_ROOT = "/api/subject/agent-templates"


class TemplateProtocol:
    """供实例管理 Scheme 和 Subject 浏览器入口复用。"""

    def __init__(self, templates: Templates, agentconf_db: Path | None) -> None:
        self._agentconf_db = agentconf_db
        actions = {
            "template_list": templates.list,
            "template_get": templates.get,
            "template_revisions": templates.revisions,
            "template_create": templates.create,
            "template_update": templates.update,
            "template_archive": templates.archive,
            "template_endpoints": self.endpoints,
        }
        self._handlers = {action: (call, signature(call)) for action, call in actions.items()}

    def endpoints(self, *, cursor: str | None = None) -> dict:
        """分页返回部署中 LLM 端点的名字。"""
        after = "" if cursor is None else text(cursor, 640)
        try:
            with AgentsConfig(self._agentconf_db, read_only=True) as client:
                names = sorted(
                    {
                        item.name
                        for item in client.list_model_endpoints(model_type="llm")
                        if item.name > after
                    }
                )
        except Exception as exc:
            raise SubjectError("PROVIDER_UNAVAILABLE", "无法读取 Agentconf 模型端点") from exc
        return {"items": names[:64], "next_cursor": names[63] if len(names) > 64 else None}

    def invoke(self, principal: str, action: str, arguments: dict) -> dict | Write:
        """核对动作输入后调用模板存储或端点适配器。"""
        if not isinstance(arguments, dict) or action not in self._handlers:
            raise SubjectError("INVALID_ARGUMENT", "模板动作或参数无效")
        call, parameters = self._handlers[action]
        positional = (principal,) if action == "template_create" else ()
        try:
            parameters.bind(*positional, **arguments)
        except TypeError as exc:
            raise SubjectError("INVALID_ARGUMENT", "模板动作的参数不完整或多余") from exc
        return call(*positional, **arguments)
