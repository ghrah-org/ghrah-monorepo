"""质检运行时装配、配置校验、Provider 与 Worker 生命周期测试。"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import (
    ResourceNamespace,
    ServiceAccessRule,
    StaticIdentityConfig,
    Subject,
)
from ghrah_kernel.provider import ProviderFault
from ghrah_quality.domain.models import SnapshotEntry, SnapshotView, SubjectRef, sha256_digest
from ghrah_quality.runtime.bootstrap import (
    QualityRuntimeConfig,
    build_runtime,
    supervise_runtime,
)
from ghrah_quality.runtime.store import QualityStore

GOOD_DESCRIPTION = (
    "处理退款申请时核对订单与政策，给出清晰、可执行且有边界和停止条件的客服回复流程。"
)
GOOD_BODY = "# 流程\n\n1. 核对订单。\n2. 给出答复。\n"


def _kernel_worker(tmp_path: Path, configuration: dict | None = None):
    raw = configuration or {"quality_db": str(tmp_path / "quality.sqlite3")}
    return SimpleNamespace(
        endpoint=object(), enrollment="test-enrollment", caller=None, configuration=raw
    )


def _submit_body(subject: SubjectRef) -> dict[str, object]:
    return {
        "idempotency_key": "runtime_test_0001",
        "subject": {
            "kind": subject.kind,
            "id": subject.id,
            "digest": subject.digest,
        },
        "policy_id": "structure.v1",
    }


def _valid_snapshot(subject: SubjectRef) -> SnapshotView:
    raw = (f"---\nname: demo\ndescription: {GOOD_DESCRIPTION}\n---\n{GOOD_BODY}").encode()
    entry = SnapshotEntry("skills/demo/SKILL.md", hashlib.sha256(raw).hexdigest(), raw)
    return SnapshotView(subject, subject.digest, (entry,))


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({}, "quality_db"),
        ({"quality_db": ""}, "quality_db"),
        ({"quality_db": "relative.sqlite3"}, "data_dir"),
        ({"quality_db": "C:/quality.sqlite3", "max_concurrent_inspections": True}, "整数"),
        ({"quality_db": "C:/quality.sqlite3", "max_concurrent_inspections": 0}, "整数"),
        ({"quality_db": "C:/quality.sqlite3", "max_concurrent_inspections": 9}, "整数"),
        ({"quality_db": "C:/quality.sqlite3", "poll_min_ms": 0}, "整数"),
        ({"quality_db": "C:/quality.sqlite3", "poll_min_ms": 600, "poll_max_ms": 500}, "不得大于"),
        ({"quality_db": "C:/quality.sqlite3", "model_gateway_binding": "model/default"}, "模型"),
    ],
)
def test_runtime_config_rejects_invalid_values(raw: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        QualityRuntimeConfig.from_mapping(raw)


def test_runtime_config_resolves_data_dir_and_defaults(tmp_path: Path) -> None:
    config = QualityRuntimeConfig.from_mapping(
        {"quality_db": "quality.sqlite3", "data_dir": str(tmp_path), "poll_min_ms": 25}
    )
    assert config.db_path == (tmp_path / "quality.sqlite3").resolve()
    assert config.max_concurrent_inspections == 2
    assert config.poll_min_seconds == 0.025
    assert config.poll_max_seconds == 5.0


def test_quality_store_initialization_is_reentrant(tmp_path: Path) -> None:
    path = tmp_path / "quality.sqlite3"
    QualityStore(path).initialize()
    QualityStore(path).initialize()
    with closing(sqlite3.connect(path)) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert {"schema_migrations", "inspections", "reports", "advisor_jobs"} <= tables


def test_runtime_provider_and_worker_share_one_service(tmp_path: Path) -> None:
    subject = SubjectRef(
        "ability_candidate", "cand_runtime_fixture", sha256_digest({"candidate": "runtime"})
    )
    worker = _kernel_worker(tmp_path)
    runtime = build_runtime(
        worker, snapshots=SimpleNamespace(open=lambda ref: _valid_snapshot(ref))
    )

    async def exercise() -> dict[str, object]:
        submitted = await runtime.provider.invoke_handler(
            None, "inspection_submit", _submit_body(subject)
        )
        assert submitted.reported_effect == "EFFECT_OCCURRED"
        assert submitted.value["created"] is True
        assert await runtime.worker.run_once() is True
        inspection_id = submitted.value["inspection_id"]
        result = await runtime.provider.invoke_handler(
            None, "inspection_get", {"inspection_id": inspection_id}
        )
        assert result.reported_effect == "NO_EFFECT"
        return result.value

    view = asyncio.run(exercise())
    assert runtime.config.db_path.is_file()
    assert [scheme["name"] for scheme in runtime.provider.schemes] == ["quality"]
    assert runtime.provider.open_handler(None, "/")["actions"]
    assert view["status"] == "succeeded"
    assert view["verdict"] == "pass"
    assert view["report"]["report_digest"]
    assert view["report"]["coverage"]["evaluated_members"] == ["skills/demo/SKILL.md"]


def test_runtime_without_core_adapter_fails_explicitly(tmp_path: Path) -> None:
    subject = SubjectRef(
        "ability_candidate", "cand_no_core_adapter", sha256_digest({"candidate": "unavailable"})
    )
    runtime = build_runtime(_kernel_worker(tmp_path))

    async def exercise() -> dict[str, object]:
        submitted = await runtime.provider.invoke_handler(
            None, "inspection_submit", _submit_body(subject)
        )
        assert await runtime.worker.run_once() is True
        result = await runtime.provider.invoke_handler(
            None, "inspection_get", {"inspection_id": submitted.value["inspection_id"]}
        )
        return result.value

    view = asyncio.run(exercise())
    assert view["status"] == "failed"
    assert view["verdict"] is None
    assert view["report"] is None
    assert view["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert view["error"]["retryable"] is True


def test_runtime_publication_scheme_and_admin_guard(tmp_path: Path) -> None:
    raw = {
        "quality_db": str(tmp_path / "quality.sqlite3"),
        "administrator": "principal-admin",
        "observer_publication": {"target": "observer"},
    }
    runtime = build_runtime(_kernel_worker(tmp_path, raw))
    assert [scheme["name"] for scheme in runtime.provider.schemes] == ["quality", "lifecycle"]
    context = SimpleNamespace(principal="principal-other")
    with pytest.raises(ProviderFault) as denied:
        asyncio.run(runtime.provider.invoke_handler(context, "publish_ui", {}))
    assert denied.value.code == "ACCESS_DENIED"
    assert denied.value.effect == "NO_EFFECT"


def test_provider_open_issues_grant_limited_by_principal_and_scheme(tmp_path: Path) -> None:
    observer = Subject("ghrah", "observer", "service")
    evolution = Subject("ghrah", "evolution", "service")
    identities = StaticIdentityConfig(
        (observer, evolution),
        (),
        (ResourceNamespace("system", observer.ref),),
        (),
        GrantLifetime("instance"),
        (
            ServiceAccessRule(
                "observer-quality",
                "system",
                "quality",
                ("inspection_submit", "inspection_get", "inspection_list", "policy_list"),
                subject=observer.ref,
            ),
            ServiceAccessRule(
                "evolution-quality",
                "system",
                "quality",
                ("inspection_submit", "inspection_get"),
                subject=evolution.ref,
            ),
        ),
    )
    raw = {
        "quality_db": str(tmp_path / "quality.sqlite3"),
        "service_id": "quality",
        "identities": identities.to_dict(),
    }
    runtime = build_runtime(_kernel_worker(tmp_path, raw))
    runtime.provider.bound["quality-scheme"] = {"name": "quality"}
    opened = runtime.provider.open_handler(
        SimpleNamespace(scheme_id="quality-scheme", principal=observer.ref), "/"
    )
    assert opened["actions"] == [
        "inspection_get",
        "inspection_list",
        "inspection_submit",
        "policy_list",
    ]
    assert opened["grant"]["principal"] == observer.ref
    limited = runtime.provider.open_handler(
        SimpleNamespace(scheme_id="quality-scheme", principal=evolution.ref), "/"
    )
    assert limited["actions"] == ["inspection_get", "inspection_submit"]
    with pytest.raises(ProviderFault) as denied:
        runtime.provider.open_handler(
            SimpleNamespace(scheme_id="quality-scheme", principal="unregistered"), "/"
        )
    assert denied.value.code == "ACCESS_DENIED"


def test_supervise_starts_bounded_workers_and_cancels_on_provider_exit(tmp_path: Path) -> None:
    config = QualityRuntimeConfig(tmp_path / "unused.sqlite3", 3, 10, 20)

    class Provider:
        def __init__(self) -> None:
            self.stop = asyncio.Event()
            self.cancelled = False

        async def serve(self) -> None:
            try:
                await self.stop.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise

    class Worker:
        def __init__(self) -> None:
            self.active = 0
            self.calls: list[tuple[float, float | None]] = []
            self.all_active = asyncio.Event()

        async def run_forever(
            self, poll_seconds: float = 0.25, poll_max_seconds: float | None = None
        ) -> None:
            self.calls.append((poll_seconds, poll_max_seconds))
            self.active += 1
            if self.active == 3:
                self.all_active.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.active -= 1

    async def exercise() -> None:
        provider, worker = Provider(), Worker()
        task = asyncio.create_task(supervise_runtime(provider, worker, config))
        await asyncio.wait_for(worker.all_active.wait(), 1)
        assert worker.active == 3
        assert worker.calls == [(0.01, 0.02)] * 3
        provider.stop.set()
        await asyncio.wait_for(task, 1)
        assert worker.active == 0
        assert provider.cancelled is False

    asyncio.run(exercise())


def test_supervise_cancels_provider_when_worker_fails(tmp_path: Path) -> None:
    config = QualityRuntimeConfig(tmp_path / "unused.sqlite3", 1, 10, 20)

    class Provider:
        def __init__(self) -> None:
            self.cancelled = False

        async def serve(self) -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise

    class Worker:
        async def run_forever(
            self, poll_seconds: float = 0.25, poll_max_seconds: float | None = None
        ) -> None:
            del poll_seconds, poll_max_seconds
            raise RuntimeError("worker crashed")

    async def exercise() -> tuple[RuntimeError, Provider]:
        provider = Provider()
        with pytest.raises(RuntimeError, match="worker crashed") as caught:
            await asyncio.wait_for(supervise_runtime(provider, Worker(), config), 1)
        return caught.value, provider

    error, provider = asyncio.run(exercise())
    assert str(error) == "worker crashed"
    assert provider.cancelled is True
