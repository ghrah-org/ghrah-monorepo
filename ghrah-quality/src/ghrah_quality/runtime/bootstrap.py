"""质检服务的真实运行时装配：校验启动配置、共享持久化并托管唯一 Worker。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import Worker

from ..app import InspectionService
from ..domain.models import SnapshotView, SubjectRef
from ..ports import (
    AdvisorGateway,
    Clock,
    IdStore,
    SnapshotError,
    SnapshotReader,
    SystemClock,
    Uuid7Store,
)
from .contribution import OBSERVER_CONTRIBUTIONS
from .core_ports import KernelSnapshotReader, _valid_path
from .provider import (
    QUALITY_ACTIONS,
    QUALITY_SCHEME,
    invoke_quality,
    open_quality_resource,
)
from .store import QualityStore
from .worker import QualityWorker

LIFECYCLE_SCHEME = {
    "name": "lifecycle",
    "contract": "ghrah.service-lifecycle/v1",
    "actions": ["publish_ui"],
}


class UnavailableSnapshotReader:
    """在 Core 只读快照动作尚未提供时，明确使检查失败而非伪造通过。"""

    def open(self, subject: SubjectRef) -> SnapshotView:
        """对任何受检引用报告平台依赖暂时不可用。"""
        raise SnapshotError(
            "DEPENDENCY_UNAVAILABLE",
            f"Core 只读快照接口尚未接入，无法读取 {subject.kind}/{subject.id}",
            retryable=True,
        )


@dataclass(frozen=True, slots=True)
class QualityRuntimeConfig:
    """经过校验的非秘密运行时配置。"""

    db_path: Path
    max_concurrent_inspections: int = 2
    poll_min_ms: int = 500
    poll_max_ms: int = 5000
    model_gateway_binding: str | None = None
    core_binding: str | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> QualityRuntimeConfig:
        """从启动投影解析数据库、并发、轮询边界与可选模型绑定。"""
        database = _resolve_database(raw)
        concurrency = _integer(raw, "max_concurrent_inspections", 2, 1, 8)
        poll_min = _integer(raw, "poll_min_ms", 500, 1, 60000)
        poll_max = _integer(raw, "poll_max_ms", 5000, 1, 60000)
        if poll_min > poll_max:
            raise ValueError("poll_min_ms 不得大于 poll_max_ms")
        binding = raw.get("model_gateway_binding")
        if binding is not None and (
            not isinstance(binding, str)
            or not binding.startswith("/")
            or binding.strip() != binding
            or len(binding) > 512
        ):
            raise ValueError("模型网关绑定 model_gateway_binding 必须是以 / 开头的 Kernel 资源路径")
        core_binding = raw.get("core_binding")
        if core_binding is not None and not _valid_path(core_binding):
            raise ValueError("core_binding 必须是以 / 开头的 Kernel 资源路径")
        return cls(database, concurrency, poll_min, poll_max, binding, core_binding)

    @property
    def poll_min_seconds(self) -> float:
        """最小空闲轮询间隔（秒）。"""
        return self.poll_min_ms / 1000

    @property
    def poll_max_seconds(self) -> float:
        """最大空闲轮询间隔（秒）。"""
        return self.poll_max_ms / 1000


def _integer(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} 必须是 {minimum}..{maximum} 的整数")
    return value


def _resolve_database(raw: Mapping[str, Any]) -> Path:
    value = raw.get("quality_db")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("quality_db 必须是非空路径")
    database = Path(value).expanduser()
    if not database.is_absolute():
        data_dir = raw.get("data_dir")
        if not isinstance(data_dir, str) or not data_dir.strip():
            raise ValueError("quality_db 为相对路径时必须同时提供 data_dir")
        database = Path(data_dir).expanduser() / database
    return database.resolve()


@dataclass(slots=True)
class QualityRuntime:
    """同一进程生命周期内的服务、Provider 与质检 Worker。"""

    config: QualityRuntimeConfig
    store: QualityStore
    service: InspectionService
    worker: QualityWorker
    provider: Provider


def build_runtime(
    kernel_worker: Worker,
    raw_config: Mapping[str, Any] | None = None,
    *,
    snapshots: SnapshotReader | None = None,
    clock: Clock | None = None,
    ids: IdStore | None = None,
    advisors: AdvisorGateway | None = None,
) -> QualityRuntime:
    """建立唯一 SQLite 仓储，装配 Provider 与共享同一服务实例的 Worker。"""
    configuration = kernel_worker.configuration if raw_config is None else raw_config
    config = QualityRuntimeConfig.from_mapping(configuration)
    store = QualityStore(config.db_path)
    store.initialize()
    actual_clock = clock if clock is not None else SystemClock()
    actual_ids = ids if ids is not None else Uuid7Store()
    reader = snapshots
    if reader is None:
        if config.core_binding is not None:
            reader = KernelSnapshotReader(
                getattr(kernel_worker, "caller", None), path=config.core_binding
            )
        else:
            reader = UnavailableSnapshotReader()
    actual_advisors = advisors
    if actual_advisors is None and config.model_gateway_binding is not None:
        from .model_gateway import KernelAdvisorGateway

        actual_advisors = KernelAdvisorGateway(
            getattr(kernel_worker, "caller", None),
            path=config.model_gateway_binding,
        )
    service = InspectionService(store, actual_clock, actual_ids, reader, advisors=actual_advisors)
    worker = QualityWorker(store, actual_clock, actual_ids, reader, advisors=actual_advisors)
    provider = _make_provider(kernel_worker, configuration, service)
    return QualityRuntime(config, store, service, worker, provider)


def _make_provider(
    kernel_worker: Worker,
    configuration: Mapping[str, Any],
    service: InspectionService,
) -> Provider:
    publication = configuration.get("observer_publication")
    schemes = [QUALITY_SCHEME]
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
        raise ValueError("签发质检资源许可需要 service_id")

    def open_resource(context, path: str) -> dict[str, object]:
        if identities is None:
            return _open_for(context, path)
        assert isinstance(service_id, str)
        scheme = provider.bound[context.scheme_id]["name"]
        actions = {
            QUALITY_SCHEME["name"]: set(QUALITY_ACTIONS),
            LIFECYCLE_SCHEME["name"]: set(LIFECYCLE_SCHEME["actions"]),
        }.get(scheme)
        if actions is None or path != "/":
            raise ProviderFault("NOT_FOUND", "质检资源不存在", effect="NO_EFFECT")
        try:
            grant = identities.grant(context.principal, "system", service_id)
        except ValueError as exc:
            raise ProviderFault("ACCESS_DENIED", "未获质检资源许可", effect="NO_EFFECT") from exc
        allowed = sorted(actions & set(grant["allowed_actions"]))
        if not allowed:
            raise ProviderFault("ACCESS_DENIED", "未获质检动作许可", effect="NO_EFFECT")
        return {
            "result": "opened",
            "provider_object_id": "/",
            "actions": allowed,
            "grant": {**grant, "allowed_actions": allowed},
        }

    async def invoke(context, action: str, arguments: Any) -> ProviderResult:
        if action == "publish_ui":
            if publication is None:
                raise ProviderFault("UNKNOWN_ACTION", "方案未声明该发布动作", effect="NO_EFFECT")
            if context.principal != configuration.get("administrator"):
                raise ProviderFault("ACCESS_DENIED", "需要系统管理权限", effect="NO_EFFECT")
            from ghrah_observer_backend.publication import publish_ui

            return await publish_ui(
                kernel_worker.caller,
                dict(configuration),
                arguments,
                contributions=OBSERVER_CONTRIBUTIONS,
            )
        result = invoke_quality(service, action, arguments)
        return ProviderResult(result.value, result.effect)

    provider = Provider(
        kernel_worker.endpoint,
        kernel_worker.enrollment,
        schemes,
        open_handler=open_resource,
        invoke_handler=invoke,
    )
    return provider


def _open_for(context, path: str) -> dict[str, object]:
    del context
    return open_quality_resource(path)


async def supervise_runtime(
    provider: Provider, worker: QualityWorker, config: QualityRuntimeConfig
) -> None:
    """托管 Provider 与有界 Worker 池；任一侧退出或失败时取消另一侧。"""
    tasks: list[asyncio.Task[None]] = [asyncio.create_task(provider.serve())]
    tasks.extend(
        asyncio.create_task(
            worker.run_forever(
                poll_seconds=config.poll_min_seconds,
                poll_max_seconds=config.poll_max_seconds,
            )
        )
        for _ in range(config.max_concurrent_inspections)
    )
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


async def run_quality(kernel_worker: Worker) -> None:
    """从 Kernel 注入的配置启动并托管真实质检服务。"""
    runtime = build_runtime(kernel_worker)
    await supervise_runtime(runtime.provider, runtime.worker, runtime.config)
