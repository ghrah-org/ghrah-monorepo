# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务门面：create / status / result / list 与生命周期。"""

from __future__ import annotations

import asyncio

import ghrah.subject.quality.service as service_module
import pytest
from ghrah.subject.quality.errors import (
    QualityNotFoundError,
    QualityNotReadyError,
    QualityRequestError,
    QualityUnavailableError,
)
from ghrah.subject.quality.models import (
    CheckState,
    ItemStatus,
    Severity,
    Verdict,
)
from ghrah.subject.quality.service import QualityCheckService, QualityCheckSettings
from ghrah.subject.quality.store import CheckStore
from ghrah.subject.quality.task import build_task

from .domain_helpers import all_pass_items, failing_item, make_package
from .service_helpers import _service, _wait


async def test_create_status_result_list_happy_path(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    service = _service(all_pass_items())
    try:
        handle = await service.create(root=root, package=package)
        assert handle.state is CheckState.QUEUED
        assert (root / handle.check_id).is_dir()

        status = await _wait(service, root, handle.check_id)
        assert status.state is CheckState.DONE
        assert status.progress.items_done == status.progress.items_total
        assert status.engine.model == "fake"

        report = await service.result(root=root, check_id=handle.check_id)
        assert report.verdict is Verdict.PASS
        assert report.check_id == handle.check_id

        page = await service.list(root=root)
        assert [item.check_id for item in page.items] == [handle.check_id]
        assert page.items[0].verdict is Verdict.PASS
        assert page.items[0].target_skill == "demo-guide"
    finally:
        await service.aclose()


async def test_model_failure_lands_in_report_as_advisory(tmp_path):
    package = make_package(tmp_path / "pkg")
    items = all_pass_items()
    items[0] = failing_item("S1", severity=Severity.HIGH, detail="frontmatter 与声明不一致")
    service = _service(items)
    try:
        handle = await service.create(root=tmp_path / "checks", package=package)
        await _wait(service, tmp_path / "checks", handle.check_id)
        report = await service.result(root=tmp_path / "checks", check_id=handle.check_id)
        assert report.verdict is Verdict.PASS_WITH_WARN
        assert report.admissible_for_evolution is True
        assert report.static.skill.items[0].suggestion
    finally:
        await service.aclose()


async def test_relative_root_is_rejected(tmp_path):
    package = make_package(tmp_path / "pkg")
    service = _service(all_pass_items())
    try:
        with pytest.raises(QualityRequestError, match="绝对路径"):
            await service.create(root="checks", package=package)
    finally:
        await service.aclose()


async def test_root_inside_package_is_rejected(tmp_path):
    package = make_package(tmp_path / "pkg")
    service = _service(all_pass_items())
    try:
        with pytest.raises(QualityRequestError, match="不得落在"):
            await service.create(root=package / "checks", package=package)
    finally:
        await service.aclose()


async def test_missing_package_is_rejected(tmp_path):
    service = _service(all_pass_items())
    try:
        with pytest.raises(QualityRequestError, match="不存在"):
            await service.create(root=tmp_path / "checks", package=tmp_path / "nope")
    finally:
        await service.aclose()


async def test_no_agentconf_endpoint_fails_before_creating_task(tmp_path, monkeypatch):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    monkeypatch.setattr(service_module, "discover_tool_capable_endpoints", lambda path: [])
    service = QualityCheckService(settings=QualityCheckSettings(default_model_endpoint=None))
    try:
        with pytest.raises(QualityUnavailableError, match="没有支持函数调用"):
            await service.create(root=root, package=package)
        # 任务库可能已建（恢复扫描会打开它），但不能有任何任务行。
        assert (await service.list(root=root)).items == []
    finally:
        await service.aclose()


async def test_multiple_agentconf_endpoints_are_not_guessed(tmp_path, monkeypatch):
    package = make_package(tmp_path / "pkg")
    monkeypatch.setattr(
        service_module,
        "discover_tool_capable_endpoints",
        lambda path: ["model-a", "model-b"],
    )
    service = QualityCheckService(settings=QualityCheckSettings(default_model_endpoint=None))
    try:
        with pytest.raises(QualityUnavailableError) as caught:
            await service.create(root=tmp_path / "checks", package=package)
        # 候选名必须回传，调用方一行配置就能解决。
        assert "model-a" in str(caught.value)
        assert "model-b" in str(caught.value)
    finally:
        await service.aclose()


def test_endpoint_resolution_prefers_explicit_then_settings_then_agentconf(tmp_path, monkeypatch):
    package = make_package(tmp_path / "pkg")

    def _no_discovery(path):
        raise AssertionError("显式端点存在时不应访问 agentconf")

    service = QualityCheckService(settings=QualityCheckSettings(default_model_endpoint="fallback"))
    task, _ = build_task(package=package, model_endpoint="explicit")
    monkeypatch.setattr(service_module, "discover_tool_capable_endpoints", _no_discovery)
    assert service._resolve_endpoint(task) == "explicit"

    task, _ = build_task(package=package)
    assert service._resolve_endpoint(task) == "fallback"


def test_unique_agentconf_endpoint_is_used_automatically(tmp_path, monkeypatch):
    package = make_package(tmp_path / "pkg")
    monkeypatch.setattr(
        service_module,
        "discover_tool_capable_endpoints",
        lambda path: ["only-one"],
    )
    service = QualityCheckService()
    task, _ = build_task(package=package)
    assert service._resolve_endpoint(task) == "only-one"


async def test_result_before_completion_is_not_ready(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    task, facts = build_task(package=package)
    seed = CheckStore(root)
    try:
        seed.create(task, facts)
    finally:
        seed.close()

    service = _service(all_pass_items())
    try:
        with pytest.raises(QualityNotReadyError) as caught:
            await service.result(root=root, check_id=task.check_id)
        assert caught.value.state == str(CheckState.QUEUED)
    finally:
        await service.aclose()


async def test_unknown_check_id_is_not_found(tmp_path):
    service = _service(all_pass_items())
    try:
        with pytest.raises(QualityNotFoundError):
            await service.status(root=tmp_path / "checks", check_id="a" * 32)
        with pytest.raises(QualityNotFoundError):
            await service.result(root=tmp_path / "checks", check_id="b" * 32)
    finally:
        await service.aclose()


async def test_close_interrupts_running_task(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    started = asyncio.Event()

    class BlockingEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            started.set()
            await asyncio.sleep(3600)

    service = QualityCheckService(engine_factory=lambda task, store: BlockingEngine())
    handle = await service.create(root=root, package=package)
    await asyncio.wait_for(started.wait(), timeout=5)
    await service.aclose()
    try:
        status = await service.status(root=root, check_id=handle.check_id)
        assert status.state is CheckState.INTERRUPTED
    finally:
        # aclose 后查询会重新打开任务库；测试结束前再关一次，避免泄漏连接。
        await service.aclose()


async def test_progress_is_visible_while_running(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    gate = asyncio.Event()
    seen: list[object] = []

    class SlowEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            if on_event is not None:
                from ghrah.subject.quality.engine.base import EngineEvent

                on_event(EngineEvent(kind="tool", detail="grep rm -rf", turns=1, tool_calls=1))
            gate.set()
            await asyncio.sleep(3600)

    service = QualityCheckService(engine_factory=lambda task, store: SlowEngine())
    handle = await service.create(root=root, package=package)
    await asyncio.wait_for(gate.wait(), timeout=5)
    status = await service.status(root=root, check_id=handle.check_id)
    seen.append(status.state)
    assert status.state is CheckState.RUNNING
    assert status.progress.current == "grep rm -rf"
    await service.aclose()


async def test_failed_engine_marks_task_failed(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"

    class BrokenEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            raise RuntimeError("模型掉线")

    service = QualityCheckService(engine_factory=lambda task, store: BrokenEngine())
    try:
        handle = await service.create(root=root, package=package)
        status = await _wait(service, root, handle.check_id)
        assert status.state is CheckState.FAILED
        assert status.error is not None
        assert status.error.code == "internal"
        with pytest.raises(QualityNotReadyError):
            await service.result(root=root, check_id=handle.check_id)
        page = await service.list(root=root)
        assert page.items[0].state is CheckState.FAILED
    finally:
        await service.aclose()


async def test_skip_items_are_reported_unresolved(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    items = all_pass_items()
    items[2] = items[2].model_copy(
        update={"status": ItemStatus.SKIP, "detail": "无法裁决：正文读不出来"}
    )
    service = _service(items)
    try:
        handle = await service.create(root=root, package=package)
        await _wait(service, root, handle.check_id)
        report = await service.result(root=root, check_id=handle.check_id)
        assert "S3" in report.unresolved
        assert report.verdict is Verdict.PASS
    finally:
        await service.aclose()
