# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务生命周期：待启动、显式启动与重试、结束任务。"""

from __future__ import annotations

import asyncio
import os

import pytest
from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.errors import QualityNotReadyError, QualityUnavailableError
from ghrah.subject.quality.models import CheckState, Verdict, utc_now
from ghrah.subject.quality.service import QualityCheckService, QualityCheckSettings
from ghrah.subject.quality.store import host_name

from .domain_helpers import all_pass_items, make_package
from .service_helpers import (
    _STALE,
    _seed_crashed_task,
    _service,
    _wait,
    _wait_state,
)


async def test_create_without_auto_start_leaves_pending(tmp_path):
    """auto_start=False 只入库：不建引擎、不开跑，列表里是 pending。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    built: list[str] = []

    def factory(task, store):
        built.append(task.check_id)
        return FakeEngine(all_pass_items())

    service = QualityCheckService(engine_factory=factory)
    try:
        handle = await service.create(root=root, package=package, auto_start=False)
        assert handle.state is CheckState.PENDING
        assert built == []

        status = await service.status(root=root, check_id=handle.check_id)
        assert status.state is CheckState.PENDING
        assert status.heartbeat_at is None
        assert status.owner_pid is None

        page = await service.list(root=root)
        assert page.items[0].state is CheckState.PENDING
    finally:
        await service.aclose()


async def test_start_runs_a_pending_task(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    service = _service(all_pass_items())
    try:
        handle = await service.create(root=root, package=package, auto_start=False)
        status = await service.start(root=root, check_id=handle.check_id)
        assert status.state in {CheckState.QUEUED, CheckState.RUNNING, CheckState.DONE}

        final = await _wait(service, root, handle.check_id)
        assert final.state is CheckState.DONE
        report = await service.result(root=root, check_id=handle.check_id)
        assert report.verdict is Verdict.PASS
    finally:
        await service.aclose()


async def test_start_rejects_a_done_task(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    service = _service(all_pass_items())
    try:
        handle = await service.create(root=root, package=package)
        await _wait(service, root, handle.check_id)
        with pytest.raises(QualityNotReadyError):
            await service.start(root=root, check_id=handle.check_id)
    finally:
        await service.aclose()


async def test_start_refuses_task_held_by_live_owner(tmp_path):
    """别的活进程已把它排进队列（心跳新鲜）时，显式启动不能把同一条任务跑第二遍。"""

    task = _seed_crashed_task(
        tmp_path,
        check_id="e" * 32,
        state=CheckState.QUEUED,
        heartbeat=utc_now(),
        owner_pid=os.getpid(),
        owner_host=host_name(),
    )
    service = _service(all_pass_items())
    try:
        with pytest.raises(QualityNotReadyError, match="已被其它执行者认领"):
            await service.start(root=tmp_path / "checks", check_id=task.check_id)
    finally:
        await service.aclose()


async def test_start_interrupted_task_counts_an_attempt(tmp_path):
    task = _seed_crashed_task(
        tmp_path,
        check_id="f" * 32,
        state=CheckState.INTERRUPTED,
        heartbeat=_STALE,
    )
    service = _service(all_pass_items())
    try:
        await service.start(root=tmp_path / "checks", check_id=task.check_id)
        final = await _wait(service, tmp_path / "checks", task.check_id)
        assert final.state is CheckState.DONE
        assert final.attempts == 1
    finally:
        await service.aclose()


async def test_start_engine_failure_marks_task_failed(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"

    def factory(task, store):
        raise QualityUnavailableError("端点不可用")

    service = QualityCheckService(engine_factory=factory)
    try:
        handle = await service.create(root=root, package=package, auto_start=False)
        with pytest.raises(QualityUnavailableError):
            await service.start(root=root, check_id=handle.check_id)
        status = await service.status(root=root, check_id=handle.check_id)
        assert status.state is CheckState.FAILED
        assert status.error is not None
        assert status.error.code == "unavailable"
    finally:
        await service.aclose()


async def test_retry_failed_task_rebuilds_snapshot_from_scratch(tmp_path):
    """failed 任务重试：重新读包取证，再从头跑一遍。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    runs: list[str] = []

    class FlakyEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            runs.append(facts.body_text)
            if len(runs) == 1:
                raise RuntimeError("第一次失败")
            return await FakeEngine(all_pass_items()).run(
                task=task, facts=facts, budget=budget, on_event=on_event
            )

    service = QualityCheckService(engine_factory=lambda task, store: FlakyEngine())
    try:
        handle = await service.create(root=root, package=package)
        failed = await _wait(service, root, handle.check_id)
        assert failed.state is CheckState.FAILED
        assert failed.attempts == 0

        # 重试必须重新取证：改正文后，第二次运行看到的是新内容。
        skill_body = package / "skills" / "demo-guide" / "SKILL.md"
        skill_body.write_text(
            skill_body.read_text(encoding="utf-8") + "\n<!-- retry marker -->\n",
            encoding="utf-8",
            newline="\n",
        )

        started = await service.start(root=root, check_id=handle.check_id)
        assert started.state in {CheckState.QUEUED, CheckState.RUNNING}
        assert started.attempts == 1

        done = await _wait(service, root, handle.check_id)
        assert done.state is CheckState.DONE
        assert "retry marker" in runs[-1]
        assert "retry marker" not in runs[0]
    finally:
        await service.aclose()


async def test_retry_refuses_task_that_is_not_failed(tmp_path):
    """只有 failed 任务能重试；已完成的任务点重试是 409 语义。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    service = _service(all_pass_items())
    try:
        handle = await service.create(root=root, package=package)
        await _wait(service, root, handle.check_id)

        with pytest.raises(QualityNotReadyError, match="不可启动"):
            await service.start(root=root, check_id=handle.check_id)
    finally:
        await service.aclose()


async def test_retry_is_not_limited_by_max_attempts(tmp_path):
    """用户重试不设上限：max_attempts=1 也允许连续重试多次。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"

    class AlwaysBroken:
        async def run(self, *, task, facts, budget, on_event=None):
            raise RuntimeError("一直失败")

    service = QualityCheckService(
        settings=QualityCheckSettings(max_attempts=1),
        engine_factory=lambda task, store: AlwaysBroken(),
    )
    try:
        handle = await service.create(root=root, package=package)
        first = await _wait(service, root, handle.check_id)
        assert first.state is CheckState.FAILED

        for expected_attempts in (1, 2, 3):
            started = await service.start(root=root, check_id=handle.check_id)
            assert started.state in {CheckState.QUEUED, CheckState.RUNNING}
            assert started.attempts == expected_attempts
            failed = await _wait(service, root, handle.check_id)
            assert failed.state is CheckState.FAILED
    finally:
        await service.aclose()


async def test_cancel_running_task_lands_cancelled(tmp_path):
    """结束任务：取消执行协程并落 cancelled 终态，不等预算超时。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"

    class BlockingEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            await asyncio.Event().wait()

    service = QualityCheckService(engine_factory=lambda task, store: BlockingEngine())
    try:
        handle = await service.create(root=root, package=package)
        await _wait_state(service, root, handle.check_id, CheckState.RUNNING)

        cancelled = await service.cancel(root=root, check_id=handle.check_id)
        assert cancelled.state is CheckState.CANCELLED
        assert cancelled.finished_at is not None
        assert cancelled.owner_pid is None
        assert cancelled.heartbeat_at is None

        # 协程被取消后不会再把它改回 interrupted / done。
        await asyncio.sleep(0.05)
        after = await service.status(root=root, check_id=handle.check_id)
        assert after.state is CheckState.CANCELLED
    finally:
        await service.aclose()


async def test_cancel_finished_task_is_rejected(tmp_path):
    """已结束的任务不能再结束。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    service = _service(all_pass_items())
    try:
        handle = await service.create(root=root, package=package)
        await _wait(service, root, handle.check_id)
        with pytest.raises(QualityNotReadyError, match="不可结束"):
            await service.cancel(root=root, check_id=handle.check_id)
    finally:
        await service.aclose()


async def test_cancelled_task_is_not_retryable(tmp_path):
    """只有 failed 能重试：用户主动结束的任务不在这里复活。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"

    class BlockingEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            await asyncio.Event().wait()

    service = QualityCheckService(engine_factory=lambda task, store: BlockingEngine())
    try:
        handle = await service.create(root=root, package=package)
        await _wait_state(service, root, handle.check_id, CheckState.RUNNING)
        cancelled = await service.cancel(root=root, check_id=handle.check_id)
        assert cancelled.state is CheckState.CANCELLED

        with pytest.raises(QualityNotReadyError, match="不可启动"):
            await service.start(root=root, check_id=handle.check_id)
    finally:
        await service.aclose()
