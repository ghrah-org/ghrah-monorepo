"""自进化运行时装配：读取 worker.configuration、复用 SQLite、托管 Provider 与唯一 Worker。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import Worker

from .authority_tree import valid_binding_path
from .contribution import OBSERVER_CONTRIBUTIONS
from .core_ports import KernelCoreBinding
from .kernel_ports import KernelQualityChecker
from .model_gateway import KernelModelExecutor
from .ports import Clock, IdStore, SystemClock, Uuid7Store
from .provider import (
    EVOLUTION_ACTIONS,
    EVOLUTION_SCHEME,
    invoke_evolution,
    open_evolution_resource,
)
from .service import EvolutionService
from .store.store import EvolutionStore
from .worker import EvolutionWorker, RuntimePorts

LIFECYCLE_SCHEME = {
    "name": "lifecycle",
    "contract": "ghrah.service-lifecycle/v1",
    "actions": ["publish_ui"],
}


def _integer(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} 必须是 {minimum}..{maximum} 的整数")
    return value


def _resolve_database(raw: Mapping[str, Any]) -> Path:
    value = raw.get("evolution_db")
    if value is None:
        data_dir = raw.get("data_dir")
        if not isinstance(data_dir, str) or not data_dir.strip():
            raise ValueError("必须提供 evolution_db，或 data_dir 以定位 data_dir/evolution.db")
        return (Path(data_dir).expanduser() / "evolution.db").resolve()
    if not isinstance(value, str) or not value.strip():
        raise ValueError("evolution_db 必须是非空路径")
    database = Path(value).expanduser()
    if not database.is_absolute():
        data_dir = raw.get("data_dir")
        if not isinstance(data_dir, str) or not data_dir.strip():
            raise ValueError("evolution_db 为相对路径时必须同时提供 data_dir")
        database = Path(data_dir).expanduser() / database
    return database.resolve()


@dataclass(frozen=True, slots=True)
class EvolutionRuntimeConfig:
    """经过校验的非秘密运行时配置。"""

    db_path: Path
    poll_ms: int = 200
    evidence_page_size: int = 200
    quality_binding: str | None = None
    model_gateway_binding: str | None = None
    core_binding: str | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> EvolutionRuntimeConfig:
        """从启动投影解析数据库、轮询间隔与可选模块绑定，拒绝无效值。"""
        if not isinstance(raw, Mapping):
            raise ValueError("运行时配置必须是映射")
        bindings: dict[str, str | None] = {}
        for key in ("quality_binding", "model_gateway_binding", "core_binding"):
            binding = raw.get(key)
            if binding is not None and not valid_binding_path(binding):
                raise ValueError(f"{key} 必须是以 / 开头的 Kernel 资源路径")
            bindings[key] = binding
        return cls(
            db_path=_resolve_database(raw),
            poll_ms=_integer(raw, "poll_ms", 200, 10, 60000),
            evidence_page_size=_integer(raw, "evidence_page_size", 200, 1, 500),
            quality_binding=bindings["quality_binding"],
            model_gateway_binding=bindings["model_gateway_binding"],
            core_binding=bindings["core_binding"],
        )

    @property
    def poll_seconds(self) -> float:
        """空闲轮询间隔（秒）。"""
        return self.poll_ms / 1000


@dataclass(slots=True)
class EvolutionRuntime:
    """同一进程生命周期内的服务、Provider 与 Worker。"""

    config: EvolutionRuntimeConfig
    store: EvolutionStore
    service: EvolutionService
    worker: EvolutionWorker
    provider: Provider


def build_runtime(
    kernel_worker: Worker,
    raw_config: Mapping[str, Any] | None = None,
    *,
    ports: RuntimePorts | None = None,
    clock: Clock | None = None,
    ids: IdStore | None = None,
) -> EvolutionRuntime:
    """建立唯一 SQLite 仓储，装配 Provider 与共享同一仓储的串行 Worker。"""
    configuration = kernel_worker.configuration if raw_config is None else raw_config
    config = EvolutionRuntimeConfig.from_mapping(configuration)
    actual_clock = clock if clock is not None else SystemClock()
    actual_ids = ids if ids is not None else Uuid7Store()
    store = EvolutionStore(config.db_path, clock=actual_clock.now)
    service = EvolutionService(store, ids=actual_ids, clock=actual_clock)
    actual_ports = ports
    if actual_ports is None and any(
        binding is not None
        for binding in (
            config.quality_binding,
            config.model_gateway_binding,
            config.core_binding,
        )
    ):
        caller = getattr(kernel_worker, "caller", None)
        wired: dict[str, Any] = {}
        if config.quality_binding is not None:
            wired["quality"] = KernelQualityChecker(caller, path=config.quality_binding)
        if config.model_gateway_binding is not None:
            wired["model"] = KernelModelExecutor(caller, path=config.model_gateway_binding)
        if config.core_binding is not None:
            core = KernelCoreBinding(caller, path=config.core_binding)
            wired.update(evidence=core, baseline=core, stager=core, publisher=core)
        actual_ports = RuntimePorts(**wired)
    worker = EvolutionWorker(
        store,
        ports=actual_ports,
        ids=actual_ids,
        clock=actual_clock,
        evidence_page_size=config.evidence_page_size,
    )
    provider = _make_provider(kernel_worker, configuration, service)
    return EvolutionRuntime(config, store, service, worker, provider)


def _make_provider(
    kernel_worker: Worker,
    configuration: Mapping[str, Any],
    service: EvolutionService,
) -> Provider:
    publication = configuration.get("observer_publication")
    schemes = [EVOLUTION_SCHEME]
    if publication is not None:
        schemes.append(LIFECYCLE_SCHEME)
    raw_identities = configuration.get("identities")
    identities = (
        StaticIdentityConfig.from_dict(dict(raw_identities))
        if isinstance(raw_identities, Mapping)
        else None
    )
    service_id = configuration.get("service_id")
    if identities is not None and (not isinstance(service_id, str) or not service_id):
        raise ValueError("签发自进化资源许可需要 service_id")

    def open_resource(context: Any, path: str) -> dict[str, object]:
        if identities is None:
            return _open_resource(context, path)
        assert isinstance(service_id, str)
        scheme = provider.bound[context.scheme_id]["name"]
        actions = {
            EVOLUTION_SCHEME["name"]: set(EVOLUTION_ACTIONS),
            LIFECYCLE_SCHEME["name"]: set(LIFECYCLE_SCHEME["actions"]),
        }.get(scheme)
        if actions is None or path != "/":
            raise ProviderFault("NOT_FOUND", "自进化资源不存在", effect="NO_EFFECT")
        try:
            grant = identities.grant(context.principal, "system", service_id)
        except ValueError as exc:
            raise ProviderFault("ACCESS_DENIED", "未获自进化资源许可", effect="NO_EFFECT") from exc
        allowed = sorted(actions & set(grant["allowed_actions"]))
        if not allowed:
            raise ProviderFault("ACCESS_DENIED", "未获自进化动作许可", effect="NO_EFFECT")
        return {
            "result": "opened",
            "provider_object_id": "/",
            "actions": allowed,
            "grant": {**grant, "allowed_actions": allowed},
        }

    async def invoke(context: Any, action: str, arguments: Any) -> ProviderResult:
        if action == "publish_ui":
            if publication is None:
                raise ProviderFault("UNKNOWN_ACTION", "方案未声明该发布动作", effect="NO_EFFECT")
            if getattr(context, "principal", None) != configuration.get("administrator"):
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            from ghrah_observer_backend.publication import publish_ui

            return await publish_ui(
                kernel_worker.caller,
                dict(configuration),
                arguments,
                contributions=OBSERVER_CONTRIBUTIONS,
            )
        principal = getattr(context, "principal", None) or "unknown"
        result = invoke_evolution(service, action, arguments, principal=principal)
        return ProviderResult(result.value, result.effect)

    provider = Provider(
        kernel_worker.endpoint,
        kernel_worker.enrollment,
        schemes,
        open_handler=open_resource,
        invoke_handler=invoke,
    )
    return provider


def _open_resource(context: Any, path: str | None) -> dict[str, object]:
    del context
    return open_evolution_resource(path)


async def supervise_runtime(
    provider: Provider, worker: EvolutionWorker, config: EvolutionRuntimeConfig
) -> None:
    """托管 Provider 与唯一串行 Worker；任一侧退出或失败时取消另一侧。"""
    tasks: list[asyncio.Task[None]] = [
        asyncio.create_task(provider.serve()),
        asyncio.create_task(worker.run_forever(idle_seconds=config.poll_seconds)),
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


async def run_evolution(kernel_worker: Worker) -> None:
    """从 Kernel 注入的配置启动并托管真实自进化服务。"""
    runtime = build_runtime(kernel_worker)
    await supervise_runtime(runtime.provider, runtime.worker, runtime.config)
