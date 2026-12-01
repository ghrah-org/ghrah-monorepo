# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""API 接线：能力清单、门面方法、错误翻译与分页形状。"""

from __future__ import annotations

import asyncio

import pytest
from quality_helpers import all_pass_items, failing_item, make_package

from ghrah.core.api.interfaces import CORE_CATALOG_INTERFACES
from ghrah.core.wiring import build_core_catalog
from ghrah.quality import QualityCheckService
from ghrah.quality.engine.fake import FakeEngine
from ghrah.quality.models import CheckState, CheckStatus
from ghrah.quality.store import CheckStore
from ghrah.quality.task import build_task

_TERMINAL = {"done", "failed", "interrupted"}


async def _wait(catalog, root: str, check_id: str, timeout: float = 5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        status = await catalog.quality_status(root=root, check_id=check_id)
        if str(status.state) in _TERMINAL:
            return status
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"任务未在 {timeout}s 内结束: {status.state}")
        await asyncio.sleep(0.01)


def _catalog(items):
    service = QualityCheckService(engine_factory=lambda task, store: FakeEngine(items))
    return build_core_catalog(quality_service=service), service


def test_capabilities_are_registered():
    names = CORE_CATALOG_INTERFACES.names()
    assert "abilities.quality_create" in names
    assert "abilities.quality_status" in names
    assert "abilities.quality_result" in names
    assert "abilities.quality_list" in names
    assert "abilities.quality_start" in names


async def test_catalog_roundtrip(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = str(tmp_path / "checks")
    catalog, service = _catalog(all_pass_items())
    try:
        handle = await catalog.quality_create(root=root, package=str(package))
        assert handle.check_id
        assert handle.state == "queued"

        status = await _wait(catalog, root, handle.check_id)
        assert str(status.state) == "done"
        assert status.progress.items_done == 6

        report = await catalog.quality_result(root=root, check_id=handle.check_id)
        assert str(report.verdict) == "pass"
        assert report.reproducible is False
        assert report.static.skill.counts.passed == 6
        # 预留项必须出现在报告里，供下游区分"没查"与"通过"。
        assert [item.id for item in report.static.skill.reserved] == ["S5"]
        assert [item.id for item in report.static.operation.items] == [
            "O1",
            "O2",
            "O3",
            "O4",
        ]

        page = await catalog.quality_list(root=root)
        assert len(page.items) == 1
        assert page.items[0].check_id == handle.check_id
        assert page.items[0].ability == "fixtures.demo@0.1.0"
        assert page.items[0].target_skill == "demo-guide"
        assert page.items[0].verdict == "pass"
    finally:
        await catalog.aclose()


async def test_advisory_failure_flows_through_api(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = str(tmp_path / "checks")
    items = all_pass_items()
    items[0] = failing_item("S1", detail="frontmatter 与声明不一致")
    catalog, service = _catalog(items)
    try:
        handle = await catalog.quality_create(root=root, package=str(package))
        await _wait(catalog, root, handle.check_id)
        report = await catalog.quality_result(root=root, check_id=handle.check_id)
        assert str(report.verdict) == "pass_with_warn"
        assert report.admissible_for_evolution is True
        assert report.static.skill.items[0].suggestion
    finally:
        await catalog.aclose()


async def test_crashed_task_is_recovered_through_api(tmp_path):
    """上一个进程留下的 running 任务，经 API 查询时被认领并跑完。"""

    package = make_package(tmp_path / "pkg")
    root = str(tmp_path / "checks")
    task, facts = build_task(package=package)
    store = CheckStore(tmp_path / "checks")
    try:
        store.create(task, facts)
        store.write_status(
            CheckStatus(
                check_id=task.check_id,
                state=CheckState.RUNNING,
                created_at=task.created_at,
                started_at="2020-01-01T00:00:00Z",
                heartbeat_at="2020-01-01T00:00:00Z",
                owner_pid=999_999,
            )
        )
    finally:
        store.close()

    catalog, service = _catalog(all_pass_items())
    try:
        status = await _wait(catalog, root, task.check_id)
        assert str(status.state) == "done"
        assert status.attempts == 1
        report = await catalog.quality_result(root=root, check_id=task.check_id)
        assert str(report.verdict) == "pass"
    finally:
        await catalog.aclose()


async def test_unknown_task_maps_to_not_found(tmp_path):
    catalog, service = _catalog(all_pass_items())
    try:
        with pytest.raises(Exception) as caught:
            await catalog.quality_status(root=str(tmp_path / "checks"), check_id="a" * 32)
        assert caught.value.problem.code == "NOT_FOUND"
    finally:
        await catalog.aclose()


async def test_incomplete_task_maps_to_failed_precondition(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = str(tmp_path / "checks")
    catalog, service = _catalog(all_pass_items())
    try:
        handle = await catalog.quality_create(root=root, package=str(package))
        await _wait(catalog, root, handle.check_id)
        # 已完成的任务再查 status 是合法的；这里构造"未完成"的场景用另一个 id。
        from ghrah.quality.store import CheckStore
        from ghrah.quality.task import build_task

        task, facts = build_task(package=package)
        CheckStore(tmp_path / "checks").create(task, facts)
        with pytest.raises(Exception) as caught:
            await catalog.quality_result(root=root, check_id=task.check_id)
        assert caught.value.problem.code == "FAILED_PRECONDITION"
        assert caught.value.problem.details["state"] == "queued"
    finally:
        await catalog.aclose()


async def test_bad_root_maps_to_invalid_argument(tmp_path):
    package = make_package(tmp_path / "pkg")
    catalog, service = _catalog(all_pass_items())
    try:
        with pytest.raises(Exception) as caught:
            await catalog.quality_create(root="relative/path", package=str(package))
        assert caught.value.problem.code == "INVALID_ARGUMENT"
    finally:
        await catalog.aclose()


async def test_bad_package_maps_to_invalid_package(tmp_path):
    package = tmp_path / "empty"
    package.mkdir()
    catalog, service = _catalog(all_pass_items())
    try:
        with pytest.raises(Exception) as caught:
            await catalog.quality_create(root=str(tmp_path / "checks"), package=str(package))
        assert caught.value.problem.code == "INVALID_PACKAGE"
    finally:
        await catalog.aclose()


async def test_create_pending_then_start_through_api(tmp_path):
    """页面流程：创建不执行 → 列表里看到 pending → 点启动 → 跑完。"""

    package = make_package(tmp_path / "pkg")
    root = str(tmp_path / "checks")
    catalog, service = _catalog(all_pass_items())
    try:
        handle = await catalog.quality_create(
            root=root,
            package=str(package),
            auto_start=False,
        )
        assert str(handle.state) == "pending"

        page = await catalog.quality_list(root=root)
        assert str(page.items[0].state) == "pending"

        started = await catalog.quality_start(root=root, check_id=handle.check_id)
        assert str(started.state) in {"queued", "running", "done"}

        final = await _wait(catalog, root, handle.check_id)
        assert str(final.state) == "done"
        report = await catalog.quality_result(root=root, check_id=handle.check_id)
        assert str(report.verdict) == "pass"
    finally:
        await catalog.aclose()
