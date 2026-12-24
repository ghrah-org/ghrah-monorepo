"""共享模型网关的受管 Provider 与串行执行 Worker 装配。"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2 as httpx
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import Worker

from .chat_completions import ChatCompletionsTransport
from .gateway import GatewayRequestError, ManagedModelGateway, ModelTransport
from .models import ModelInvocation
from .store import GatewayStore
from .wire import invocation_view, parse_submit

ACTIONS = ("submit", "get", "lookup", "cancel")
GATEWAY_SCHEME = {
    "name": "model-gateway",
    "contract": "ghrah.model-gateway/v1",
    "actions": list(ACTIONS),
}


def _database(raw: Mapping[str, Any]) -> Path:
    value = raw.get("gateway_db", raw.get("model_gateway_db"))
    if value is None:
        data_dir = raw.get("data_dir")
        if not isinstance(data_dir, str) or not data_dir.strip():
            raise ValueError("必须提供 gateway_db，或 data_dir 以定位模型网关数据库")
        return (Path(data_dir).expanduser() / "model_gateway.sqlite3").resolve()
    if not isinstance(value, str) or not value.strip():
        raise ValueError("gateway_db 必须是非空路径")
    path = Path(value).expanduser()
    if not path.is_absolute():
        data_dir = raw.get("data_dir")
        if not isinstance(data_dir, str) or not data_dir.strip():
            raise ValueError("gateway_db 为相对路径时必须同时提供 data_dir")
        path = Path(data_dir).expanduser() / path
    return path.resolve()


def _purposes(raw: Mapping[str, Any]) -> tuple[str, ...]:
    value = raw.get("allowed_purposes")
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(item, str) or not item.strip() for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("allowed_purposes 必须是非空且不重复的用途字符串列表")
    return tuple(value)


@dataclass(frozen=True, slots=True)
class GatewayRuntimeConfig:
    """网关私有存储、串行轮询与允许用途的启动投影。"""

    db_path: Path
    allowed_purposes: tuple[str, ...]
    poll_ms: int = 100
    chat_completions_url: str | None = None
    model_name: str | None = None
    api_key_env: str | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> GatewayRuntimeConfig:
        """解析并拒绝缺失用途、越界轮询或不成对的模型端点配置。"""
        if not isinstance(raw, Mapping):
            raise ValueError("运行时配置必须是映射")
        poll_ms = raw.get("poll_ms", 100)
        if isinstance(poll_ms, bool) or not isinstance(poll_ms, int) or not 10 <= poll_ms <= 60000:
            raise ValueError("poll_ms 必须是 10..60000 的整数")
        url = raw.get("model_chat_completions_url")
        model = raw.get("model_name")
        env = raw.get("model_api_key_env")
        if any(value is not None for value in (url, model, env)) and any(
            not isinstance(value, str) or not value.strip() for value in (url, model)
        ):
            raise ValueError("模型端点必须同时配置 URL 与非空模型名")
        if env is not None and (not isinstance(env, str) or not env.strip()):
            raise ValueError("model_api_key_env 必须是非空环境变量名")
        return cls(
            db_path=_database(raw),
            allowed_purposes=_purposes(raw),
            poll_ms=poll_ms,
            chat_completions_url=url.strip() if isinstance(url, str) else None,
            model_name=model.strip() if isinstance(model, str) else None,
            api_key_env=env.strip() if isinstance(env, str) else None,
        )

    @property
    def poll_seconds(self) -> float:
        """空闲轮询间隔（秒）。"""
        return self.poll_ms / 1000


@dataclass(slots=True)
class GatewayRuntime:
    """共享存储的网关、Provider、执行循环与可选 HTTP 客户端。"""

    config: GatewayRuntimeConfig
    store: GatewayStore
    gateway: ManagedModelGateway
    provider: Provider
    client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        """先停网络客户端再关闭私有存储。"""
        if self.client is not None:
            await self.client.aclose()
        self.store.close()


def _open_resource(context: Any, path: str | None) -> dict[str, object]:
    """只开放根资源；具体动作授权和句柄范围由 Kernel 校验。"""
    del context
    if path not in (None, "/"):
        raise ProviderFault("NOT_FOUND", "模型网关资源不存在", effect="NO_EFFECT")
    return {"result": "opened", "provider_object_id": "/", "actions": list(ACTIONS)}


def _make_provider(
    kernel_worker: Worker,
    gateway: ManagedModelGateway,
    configuration: Mapping[str, Any] | None = None,
) -> Provider:
    raw_identities = (configuration or {}).get("identities")
    identities = (
        StaticIdentityConfig.from_dict(dict(raw_identities))
        if isinstance(raw_identities, Mapping)
        else None
    )
    service = (configuration or {}).get("service_id")
    if identities is not None and (not isinstance(service, str) or not service):
        raise ValueError("签发模型网关资源许可需要 service_id")

    def open_resource(context: Any, path: str | None) -> dict[str, object]:
        if identities is None:
            return _open_resource(context, path)
        assert isinstance(service, str)
        scheme = provider.bound[context.scheme_id]["name"]
        if scheme != GATEWAY_SCHEME["name"] or path != "/":
            raise ProviderFault("NOT_FOUND", "模型网关资源不存在", effect="NO_EFFECT")
        try:
            grant = identities.grant(context.principal, "system", service)
        except ValueError as exc:
            raise ProviderFault(
                "ACCESS_DENIED", "未获模型网关资源许可", effect="NO_EFFECT"
            ) from exc
        allowed = sorted(set(ACTIONS) & set(grant["allowed_actions"]))
        if not allowed:
            raise ProviderFault("ACCESS_DENIED", "未获模型网关动作许可", effect="NO_EFFECT")
        return {
            "result": "opened",
            "provider_object_id": "/",
            "actions": allowed,
            "grant": {**grant, "allowed_actions": allowed},
        }

    async def invoke(context: Any, action: str, arguments: Any) -> ProviderResult:
        del context
        if action not in ACTIONS:
            raise ProviderFault("UNKNOWN_ACTION", "方案未声明该模型网关动作", effect="NO_EFFECT")
        if not isinstance(arguments, dict):
            raise ProviderFault("INVALID_ARGUMENT", "Provider 参数必须是对象", effect="NO_EFFECT")
        try:
            if action == "submit":
                key, request = parse_submit(arguments)
                view = invocation_view(await gateway.submit(key, request))
                return ProviderResult(view, "EFFECT_OCCURRED")
            if action == "get":
                invocation_id = arguments.get("invocation_id")
                if not isinstance(invocation_id, str) or not invocation_id:
                    raise GatewayRequestError("INVALID_REQUEST", "调用标识必须为非空字符串")
                return ProviderResult(
                    invocation_view(await gateway.get(invocation_id)), "NO_EFFECT"
                )
            if action == "lookup":
                key = arguments.get("client_request_key")
                if not isinstance(key, str) or not key:
                    raise GatewayRequestError("INVALID_REQUEST", "提交键必须为非空字符串")
                found: ModelInvocation | None = await gateway.lookup(key)
                viewed = None if found is None else invocation_view(found)
                return ProviderResult(viewed, "NO_EFFECT")
            invocation_id = arguments.get("invocation_id")
            if not isinstance(invocation_id, str) or not invocation_id:
                raise GatewayRequestError("INVALID_REQUEST", "调用标识必须为非空字符串")
            accepted = await gateway.cancel(invocation_id)
            return ProviderResult(
                {"invocation_id": invocation_id, "accepted": accepted},
                "EFFECT_OCCURRED" if accepted else "NO_EFFECT",
            )
        except GatewayRequestError as exc:
            raise ProviderFault(exc.code, exc.message, effect="NO_EFFECT") from exc

    provider = Provider(
        kernel_worker.endpoint,
        kernel_worker.enrollment,
        [GATEWAY_SCHEME],
        open_handler=open_resource,
        invoke_handler=invoke,
    )
    return provider


def build_runtime(
    kernel_worker: Worker,
    raw_config: Mapping[str, Any] | None = None,
    *,
    transport: ModelTransport | None = None,
) -> GatewayRuntime:
    """建立独立 SQLite 网关；只注入平台持有传输器，不向调用者暴露密钥。"""
    configuration = kernel_worker.configuration if raw_config is None else raw_config
    config = GatewayRuntimeConfig.from_mapping(configuration)
    store = GatewayStore(config.db_path)
    store.initialize()
    client: httpx.AsyncClient | None = None
    actual_transport = transport
    if actual_transport is None:
        if config.chat_completions_url is None or config.model_name is None:
            store.close()
            raise ValueError("必须注入模型传输器，或配置 model_chat_completions_url 与 model_name")
        api_key: str | None = None
        if config.api_key_env is not None:
            api_key = os.environ.get(config.api_key_env)
            if not api_key:
                store.close()
                raise ValueError("配置的模型密钥环境变量未设置")
        client = httpx.AsyncClient()
        actual_transport = ChatCompletionsTransport(
            client, config.chat_completions_url, config.model_name, api_key=api_key
        )
    gateway = ManagedModelGateway(
        store, actual_transport, allowed_purposes=frozenset(config.allowed_purposes)
    )
    gateway.recover_orphans()
    try:
        provider = _make_provider(kernel_worker, gateway, configuration)
    except BaseException:
        store.close()
        raise
    return GatewayRuntime(config, store, gateway, provider, client)


async def _run_loop(runtime: GatewayRuntime) -> None:
    while True:
        if await runtime.gateway.execute_next():
            continue
        await asyncio.sleep(runtime.config.poll_seconds)


async def supervise_gateway(runtime: GatewayRuntime) -> None:
    """托管 Provider 与串行 Worker；任一侧退出或失败时取消另一侧。"""
    tasks: list[asyncio.Task[None]] = [
        asyncio.create_task(runtime.provider.serve()),
        asyncio.create_task(_run_loop(runtime)),
    ]
    try:
        done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled():
                error = task.exception()
                if error is not None:
                    raise error
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runtime.close()


async def run_gateway(kernel_worker: Worker) -> None:
    """从 Kernel 配置启动共享模型网关并托管至取消或失败。"""
    await supervise_gateway(build_runtime(kernel_worker))
