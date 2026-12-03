"""无凭据的模型连接读面与编辑掩码。"""

import json
from typing import Any
from urllib.parse import urlsplit

from agentconf.models.capability_profile import CapabilityProfile
from agentconf.models.model_endpoint import ModelEndpoint
from agentconf.models.provider import Provider
from agentconf.models.resolved import ResolvedModelEndpoint
from agentconf.models.secure import MASK, contains_mask

ENDPOINT_NAME_VIEW_BYTES = 4096


def public_origin(url: str) -> str:
    """仅公开地址的来源，保护路径、查询参数和 userinfo。"""
    parts = urlsplit(url)
    hostname = parts.hostname or ""
    if ":" in hostname:
        hostname = f"[{hostname}]"
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme}://{hostname}{port}"


def mask_secrets(value: Any) -> Any:
    """用掩码替换读面中的字符串值。"""
    if isinstance(value, str):
        return MASK
    if isinstance(value, dict):
        return {key: mask_secrets(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_secrets(item) for item in value]
    return value


def restore_secrets(value: Any, stored: Any) -> Any:
    """按同一位置回填旧秘密，拒绝没有对应值的掩码。"""
    if value == MASK:
        if not isinstance(stored, str):
            raise ValueError("掩码只能保留同位置既有字符串")
        return stored
    if isinstance(value, dict) and isinstance(stored, dict):
        return {key: restore_secrets(item, stored.get(key)) for key, item in value.items()}
    if isinstance(value, list) and isinstance(stored, list) and len(value) == len(stored):
        return [
            restore_secrets(item, previous) for item, previous in zip(value, stored, strict=True)
        ]
    if contains_mask(value):
        raise ValueError("新增值不能包含旧值掩码")
    return value


def provider_changes(provider: Provider, changes: dict) -> dict:
    """将回传的连接选项掩码映射到原值，完整校验仍由 SDK 处理。"""
    if "connection_options" in changes:
        value = changes["connection_options"]
        prior = provider.connection_options.get_secret_value()
        changes["connection_options"] = {} if value is None else restore_secrets(value, prior)
    for field in ("base_url", "api_key"):
        if field in changes and contains_mask(changes[field]):
            raise ValueError("替换的凭据不能使用掩码")
    return changes


def provider_view(provider: Provider, *, summary: bool = False) -> dict:
    """交付浏览器可显示或编辑的模型 Provider 数据。"""
    name = endpoint_name_view(provider.name, provider.id)
    provider_type = text_view(provider.provider_type)
    view = {
        "id": provider.id,
        "name": name,
        "revision": provider.revision,
        "provider_type": provider_type,
        "base_url": text_view(public_origin(provider.base_url.get_secret_value())),
        "api_key_configured": bool(provider.api_key and provider.api_key.get_secret_value()),
    }
    if name != provider.name:
        view["name_truncated"] = True
    if provider_type != provider.provider_type:
        view["provider_type_truncated"] = True
    if not summary:
        options = mask_secrets(provider.connection_options.get_secret_value())
        view["connection_options"] = (
            options if len(json.dumps(options, ensure_ascii=False).encode()) <= 20000 else None
        )
    return view


def text_view(value: str, *, suffix: str = "…") -> str:
    """把超出读取预算的旧文本缩短为摘要。"""
    if (
        len(value) <= ENDPOINT_NAME_VIEW_BYTES
        and len(json.dumps(value, ensure_ascii=False).encode()) <= ENDPOINT_NAME_VIEW_BYTES
    ):
        return value
    return value[:80] + suffix


def endpoint_name_view(name: str, resource_id: str) -> str:
    """为超出读取预算的旧名称提供可按稳定 ID 区分的摘要。"""
    return text_view(name, suffix=f"…（{resource_id}）")


def endpoint_view(endpoint: ModelEndpoint, provider_name: str) -> dict:
    """输出可编辑的端点视图，标记只交付摘要的旧名称。"""
    name = endpoint_name_view(endpoint.name, endpoint.id)
    view = {
        **endpoint.model_dump(mode="json"),
        "provider_name": endpoint_name_view(provider_name, endpoint.provider_id),
        "name": name,
    }
    if name != endpoint.name:
        view["name_truncated"] = True
    return view


def resolved_view(resolved: ResolvedModelEndpoint) -> dict:
    """输出静态解析结果与能力来源，连接参数保留在运行端。"""
    connection = resolved.connection
    return {
        "endpoint_id": resolved.endpoint_id,
        "name": endpoint_name_view(resolved.name, resolved.endpoint_id),
        "revision": resolved.revision,
        "provider_id": connection.provider_id,
        "provider_name": endpoint_name_view(connection.provider_name, connection.provider_id),
        "provider_revision": connection.provider_revision,
        "provider_type": text_view(connection.provider_type),
        "base_url": text_view(public_origin(connection.base_url.get_secret_value())),
        "api_key_configured": bool(connection.api_key and connection.api_key.get_secret_value()),
        "api_format": connection.api_format,
        "sdk_hint": connection.sdk_hint.model_dump() if connection.sdk_hint else None,
        "model_name": resolved.model.model_name,
        "model_type": resolved.model.model_type,
        "metadata_model_key": resolved.metadata.model_key if resolved.metadata else None,
        "capabilities": resolved.capabilities.model_dump(mode="json"),
        "capability_sources": resolved.capability_sources,
    }


def profile_view(profile: CapabilityProfile, *, summary: bool = False) -> dict:
    """仅显示本地档案声明，未知能力保持未声明。"""
    info = {
        "model_key": profile.model_key,
        "display_name": profile.display_name,
        "model_type": profile.model_type,
        "origin": str(profile.origin),
    }
    if not summary:
        info["capabilities"] = profile.declaration()
    return info
