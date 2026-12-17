"""模型设置经 Agentconf SDK 读写，保留引用校验及条件修改。"""

import json
import sqlite3
from inspect import signature
from pathlib import Path
from threading import Lock

from agentconf import AgentsConfig
from agentconf.exceptions import (
    AgentsConfigError,
    CapabilityInUseError,
    CapabilityNotFoundError,
    CapabilityTypeMismatchError,
    EndpointNotFoundError,
    MCPProviderNotFoundError,
    MCPServerNotFoundError,
    MigrationRequiredError,
    ProviderNotFoundError,
    ResourceAlreadyExistsError,
    ResourceInUseError,
    RevisionConflictError,
)
from agentconf.models.model_endpoint import ModelEndpointCreate, ModelEndpointUpdate
from agentconf.models.provider import ProviderCreate, ProviderUpdate
from agentconf.models.secure import contains_mask
from agentconf.storage.database import SCHEMA_VERSION
from ghrah_kernel.provider import ProviderFault, ProviderResult
from pydantic import ValidationError

from .config_requests import changed_fields, page, read_revision, read_text
from .mcp_config import MCP_ACTIONS, McpConfig, mcp_provider_fields
from .views import (
    endpoint_name_view,
    endpoint_view,
    profile_view,
    provider_changes,
    provider_view,
    resolved_view,
)

DIRECTORY = "model_endpoint_names"
ENDPOINT_NAME_LIMIT = 256
BROWSER_ACTIONS = (
    "status",
    "provider_list",
    "provider_get",
    "provider_create",
    "provider_update",
    "provider_delete",
    "provider_references",
    "endpoint_list",
    "endpoint_get",
    "endpoint_create",
    "endpoint_update",
    "endpoint_delete",
    "endpoint_resolve",
    "capability_list",
    "capability_get",
    *MCP_ACTIONS,
)
ACTIONS = (*BROWSER_ACTIONS, DIRECTORY)
WRITES = frozenset(
    action for action in ACTIONS if action.endswith(("_create", "_update", "_delete"))
)


def _provider_create_fields(config: dict) -> dict:
    if contains_mask(config):
        raise ValueError("新配置不能包含旧值掩码")
    return changed_fields(config, ProviderCreate)


def _model_formats(api_formats: list[str] | None) -> frozenset[str]:
    if api_formats is None:
        return frozenset()
    if not isinstance(api_formats, list) or not 1 <= len(api_formats) <= 64:
        raise ValueError("接口格式筛选须为非空列表")
    return frozenset(read_text(value) for value in api_formats)


def _selectable_name(name: str) -> bool:
    return len(name) <= ENDPOINT_NAME_LIMIT and not any(char in name for char in "\r\n\0")


def _validate_endpoint_name(name: str | None) -> None:
    if name is None or not _selectable_name(name):
        raise ValueError("模型端点名最多 256 个字符，且必须是单行文本")


class ModelConfig:
    """针对一个发行版配置库的请求处理。"""

    def __init__(self, path: Path | None) -> None:
        self._path = (path or Path(AgentsConfig.DEFAULT_DB_PATH)).expanduser().resolve()
        self._lock = Lock()
        mcp = McpConfig()
        handlers = {
            action: getattr(mcp if action in MCP_ACTIONS else self, action) for action in ACTIONS
        }
        self._handlers = {
            action: (handler, signature(handler)) for action, handler in handlers.items()
        }

    def invoke(self, action: str, arguments: dict, *, initialize: bool = False) -> ProviderResult:
        """打开 SDK 会话，处理请求后清理连接，错误中不输出原始配置。"""
        handler, parameters = self._handlers[action]
        may_write = action in WRITES
        effect = "NO_EFFECT"
        try:
            if not isinstance(arguments, dict):
                raise ValueError("参数须为对象")
            parameters.bind(None, **arguments)
            if len(json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode()) > 28000:
                raise ValueError("配置超过大小限制")
            with self._lock:
                missing = self._missing_database()
                if missing:
                    if action == DIRECTORY:
                        _model_formats(arguments.get("api_formats"))
                        return ProviderResult(page([], arguments.get("cursor"), str, str), effect)
                    if action == "provider_create":
                        _provider_create_fields(arguments["config"])
                    elif action == "mcp_provider_create":
                        mcp_provider_fields(arguments["config"])
                    elif action == "status" and initialize:
                        may_write = True
                    else:
                        raise ProviderFault(
                            "STORAGE_UNAVAILABLE", "Agentconf 配置库尚未初始化", effect=effect
                        )
                with AgentsConfig(self._path, read_only=not may_write) as client:
                    if missing:
                        effect = "EFFECT_OCCURRED"
                    result = handler(client, **arguments)
        except MigrationRequiredError:
            raise ProviderFault(
                "MIGRATION_REQUIRED", "Agentconf 配置库需要显式迁移", effect="NO_EFFECT"
            ) from None
        except (
            ProviderNotFoundError,
            EndpointNotFoundError,
            CapabilityNotFoundError,
            MCPProviderNotFoundError,
            MCPServerNotFoundError,
        ):
            raise ProviderFault("NOT_FOUND", "Agentconf 配置不存在", effect=effect) from None
        except RevisionConflictError:
            raise ProviderFault(
                "REVISION_CONFLICT", "配置修订已变化，请重新读取", effect=effect
            ) from None
        except ResourceInUseError, CapabilityInUseError:
            raise ProviderFault("RESOURCE_IN_USE", "配置仍被引用", effect=effect) from None
        except ResourceAlreadyExistsError:
            raise ProviderFault("CONFLICT", "配置名称重复或引用无效", effect=effect) from None
        except CapabilityTypeMismatchError, ValidationError, TypeError, ValueError:
            raise ProviderFault("INVALID_ARGUMENT", "请检查填写的连接配置", effect=effect) from None
        except AgentsConfigError, OSError, sqlite3.Error:
            effect = "UNKNOWN" if may_write else "NO_EFFECT"
            raise ProviderFault(
                "STORAGE_UNAVAILABLE", "Agentconf 配置库不可用", effect=effect
            ) from None
        if isinstance(result, ProviderResult):
            return result
        return ProviderResult(result, "EFFECT_OCCURRED" if may_write else "NO_EFFECT")

    def _missing_database(self) -> bool:
        try:
            return self._path.stat().st_size == 0
        except FileNotFoundError:
            return True

    def status(self, _client: AgentsConfig) -> dict:
        """报告 SDK 成功识别并打开的 schema。"""
        return {"schema_version": SCHEMA_VERSION}

    def provider_list(self, client: AgentsConfig, *, cursor: str | None = None) -> dict:
        """分页读取共享模型连接的脱敏摘要。"""
        return page(
            client.list_providers(),
            cursor,
            lambda item: item.id,
            lambda item: provider_view(item, summary=True),
        )

    def provider_get(self, client: AgentsConfig, *, id: str) -> dict:
        """按稳定 ID 读取 Provider 的安全编辑视图。"""
        return provider_view(client.get_provider_by_id(read_text(id)))

    def provider_create(self, client: AgentsConfig, *, config: dict) -> dict:
        """建立模型 Provider。"""
        fields = _provider_create_fields(config)
        return provider_view(client.create_provider(**fields))

    def provider_update(
        self,
        client: AgentsConfig,
        *,
        id: str,
        expected_revision: int,
        config: dict,
    ) -> dict | ProviderResult:
        """按 ID 和修订更新 Provider，省略的连接值继续沿用。"""
        old = client.get_provider_by_id(read_text(id))
        expected = read_revision(expected_revision)
        if old.revision != expected:
            raise RevisionConflictError("配置修订已变化")
        changes = provider_changes(old, changed_fields(config, ProviderUpdate))
        if not changes:
            return ProviderResult(provider_view(old), "NO_EFFECT")
        updated = client.update_provider(
            old.name,
            expected_id=old.id,
            expected_revision=expected,
            **changes,
        )
        return provider_view(updated)

    def provider_delete(self, client: AgentsConfig, *, id: str, expected_revision: int) -> dict:
        """按条件删除未被端点引用的 Provider。"""
        old = client.get_provider_by_id(read_text(id))
        client.delete_provider(
            old.name, expected_id=old.id, expected_revision=read_revision(expected_revision)
        )
        return {"id": old.id, "name": endpoint_name_view(old.name, old.id)}

    def provider_references(
        self, client: AgentsConfig, *, id: str, cursor: str | None = None
    ) -> dict:
        """列出引用 Provider 的模型端点。"""
        row = client.get_provider_by_id(read_text(id))
        references = [item for item in client.list_model_endpoints() if item.provider_id == row.id]
        return page(
            references,
            cursor,
            lambda item: item.id,
            lambda item: endpoint_name_view(item.name, item.id),
        )

    def endpoint_list(
        self,
        client: AgentsConfig,
        *,
        cursor: str | None = None,
        model_type: str | None = None,
        provider_name: str | None = None,
        api_format: str | None = None,
    ) -> dict:
        """分页读取端点，可按类型、Provider 和接口格式筛选。"""
        names = {item.id: item.name for item in client.list_providers()}
        filters = {
            "model_type": model_type,
            "provider_name": provider_name,
            "api_format": api_format,
        }
        rows = client.list_model_endpoints(
            **{key: read_text(value) for key, value in filters.items() if value is not None}
        )
        return page(
            rows,
            cursor,
            lambda item: item.id,
            lambda item: endpoint_view(item, names.get(item.provider_id, "")),
        )

    def endpoint_get(self, client: AgentsConfig, *, id: str) -> dict:
        """按稳定 ID 读取模型端点。"""
        row = client.get_model_endpoint_by_id(read_text(id))
        return endpoint_view(row, client.get_provider_by_id(row.provider_id).name)

    def endpoint_create(self, client: AgentsConfig, *, config: dict) -> dict:
        """建立端点并由 SDK 核对 Provider 和能力档案。"""
        fields = changed_fields(config, ModelEndpointCreate)
        _validate_endpoint_name(fields["name"])
        row = client.create_model_endpoint(**fields)
        return endpoint_view(row, client.get_provider_by_id(row.provider_id).name)

    def endpoint_update(
        self,
        client: AgentsConfig,
        *,
        id: str,
        expected_revision: int,
        config: dict,
    ) -> dict | ProviderResult:
        """修改端点配置与能力档案绑定。"""
        old = client.get_model_endpoint_by_id(read_text(id))
        expected = read_revision(expected_revision)
        if old.revision != expected:
            raise RevisionConflictError("配置修订已变化")
        changes = changed_fields(config, ModelEndpointUpdate)
        if "name" in changes and changes["name"] != old.name:
            _validate_endpoint_name(changes["name"])
        if not changes:
            return ProviderResult(
                endpoint_view(old, client.get_provider_by_id(old.provider_id).name), "NO_EFFECT"
            )
        row = client.update_model_endpoint(
            old.name,
            expected_id=old.id,
            expected_revision=expected,
            **changes,
        )
        return endpoint_view(row, client.get_provider_by_id(row.provider_id).name)

    def endpoint_delete(self, client: AgentsConfig, *, id: str, expected_revision: int) -> dict:
        """按 ID 和修订删除端点。"""
        row = client.get_model_endpoint_by_id(read_text(id))
        client.delete_model_endpoint(
            row.name, expected_id=row.id, expected_revision=read_revision(expected_revision)
        )
        return {"id": row.id, "name": endpoint_name_view(row.name, row.id)}

    def endpoint_resolve(self, client: AgentsConfig, *, id: str) -> dict:
        """静态解析端点，交付继承后的安全投影。"""
        row = client.get_model_endpoint_by_id(read_text(id))
        resolved = client.resolve_model_endpoint(row.name)
        if resolved.endpoint_id != row.id:
            raise RevisionConflictError("端点身份已变化")
        return resolved_view(resolved)

    def model_endpoint_names(
        self,
        client: AgentsConfig,
        *,
        cursor: str | None = None,
        api_formats: list[str] | None = None,
        name: str | None = None,
    ) -> dict:
        """给受信 Subject 提供可分页的 LLM 端点目录。"""
        formats = _model_formats(api_formats)
        if name is not None:
            if cursor is not None or not _selectable_name(read_text(name)):
                raise ValueError("精确端点能力查询参数无效")
            resolved = client.resolve_model_endpoint(name)
            api_format = resolved.connection.api_format
            if resolved.model.model_type != "llm" or (formats and api_format not in formats):
                return {"profile": None}
            caps = resolved.capabilities
            source = resolved.capability_sources.get("max_context_length")
            window = (
                caps.max_context_length
                if source not in (None, "default")
                and (resolved.metadata is None or not resolved.metadata.stale)
                else None
            )
            return {
                "profile": {
                    "api_format": api_format,
                    "model": resolved.model.model_name,
                    "context_window_tokens": window,
                    "tools": api_format in ("openai.chat_completions", "openai.responses")
                    and caps.supports_function_calling,
                    "vision": caps.supports_vision,
                    "reasoning": caps.supports_reasoning,
                }
            }
        rows = [
            item
            for item in client.list_model_endpoints(model_type="llm")
            if _selectable_name(item.name) and (not formats or item.api_format in formats)
        ]
        return page(
            rows,
            cursor,
            lambda item: item.name,
            lambda item: {
                "id": item.id,
                "name": item.name,
                "model_type": item.model_type,
            },
        )

    def capability_list(
        self,
        client: AgentsConfig,
        *,
        cursor: str | None = None,
        model_type: str | None = None,
        query: str = "",
    ) -> dict:
        """按类型和关键字查询本地能力档案。"""
        needle = read_text(query, empty=True).casefold()
        rows = client.catalog_list(
            model_type=read_text(model_type) if model_type is not None else None
        )
        matches = [
            row
            for row in rows
            if needle in row.model_key.casefold() or needle in row.display_name.casefold()
        ]
        return page(
            matches,
            cursor,
            lambda item: item.model_key,
            lambda item: profile_view(item, summary=True),
        )

    def capability_get(self, client: AgentsConfig, *, model_key: str) -> dict:
        """读取指定档案的声明字段。"""
        return profile_view(client.catalog_get(read_text(model_key)))
