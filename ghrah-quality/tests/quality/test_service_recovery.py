# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务恢复：崩溃遗留任务认领、心跳新鲜度与排队取消。"""

from __future__ import annotations

import asyncio

from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.models import CheckState, Verdict, utc_now
from ghrah.subject.quality.service import QualityCheckService, QualityCheckSettings

from .domain_helpers import all_pass_items, make_package
from .service_helpers import _seed_crashed_task, _service, _wait


async def test_recovery_reruns_orphaned_task(tmp_path):
    """崩溃后留下的 running 行会被下一个进程认领并重跑。"""

    root = tmp_path / "checks"
    task = _seed_crashed_task(tmp_path, check_id="a" * 32, state=CheckState.RUNNING)

    service = _service(all_pass_items())
    try:
        status = await _wait(service, root, task.check_id)
        assert status.state is CheckState.DONE
        assert status.attempts == 1
        report = await service.result(root=root, check_id=task.check_id)
        assert report.verdict is Verdict.PASS
    finally:
        await service.aclose()


async def test_recovery_gives_up_after_max_attempts(tmp_path):
    """超过尝试上限的遗留任务判失败，不再无限重跑。"""

    root = tmp_path / "checks"
    task = _seed_crashed_task(
        tmp_path,
        check_id="b" * 32,
        state=CheckState.RUNNING,
        attempts=2,
    )

    service = QualityCheckService(
        settings=QualityCheckSettings(max_attempts=2),
        engine_factory=lambda task, store: FakeEngine(all_pass_items()),
    )
    try:
        status = await _wait(service, root, task.check_id)
        assert status.state is CheckState.FAILED
        assert status.error is not None
        assert status.error.code == "recovered_attempts_exceeded"
    finally:
        await service.aclose()


async def test_fresh_heartbeat_is_not_stolen_from_other_process(tmp_path):
    """别的进程还在跑（心跳新鲜）时，查询不抢任务、也不改状态。"""

    root = tmp_path / "checks"
    task = _seed_crashed_task(
        tmp_path,
        check_id="c" * 32,
        state=CheckState.RUNNING,
        heartbeat=utc_now(),
    )

    service = _service(all_pass_items())
    try:
        status = await service.status(root=root, check_id=task.check_id)
        assert status.state is CheckState.RUNNING
        await asyncio.sleep(0.05)
        # 没有被本进程执行：状态仍是 running，而不是被 FakeEngine 秒成 done。
        assert (await service.status(root=root, check_id=task.check_id)).state is CheckState.RUNNING
    finally:
        await service.aclose()


async def test_recover_entry_is_explicit(tmp_path):
    """装配层可以在启动时显式触发恢复，不必等第一个请求。"""

    root = tmp_path / "checks"
    task = _seed_crashed_task(tmp_path, check_id="d" * 32, state=CheckState.QUEUED)

    service = _service(all_pass_items())
    try:
        scheduled = await service.recover(root=root)
        assert scheduled == 1
        status = await _wait(service, root, task.check_id)
        assert status.state is CheckState.DONE
    finally:
        await service.aclose()


async def test_task_cancelled_while_queued_becomes_interrupted(tmp_path):
    """排队阶段被取消的任务不能停在 queued。

    并发闸门在任务开始前等待；若取消只处理"已开始"的那段，任务库会永远停在
    ``queued``——一个再也不会开跑的假象，和谎报 running 一样会让人白等。
    """
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    started = asyncio.Event()
    release = asyncio.Event()
    created: list[str] = []

    class BlockingEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            started.set()
            await release.wait()
            return None

    def factory(task, store):
        created.append(task.check_id)
        if len(created) == 1:
            return BlockingEngine()
        return FakeEngine(all_pass_items())

    service = QualityCheckService(engine_factory=factory)
    first = await service.create(root=root, package=package)
    await asyncio.wait_for(started.wait(), timeout=5)
    second = await service.create(root=root, package=package)
    # 给第二个任务一点时间进入 _run 并卡在并发闸门上。
    await asyncio.sleep(0.05)

    await service.aclose()

    try:
        first_status = await service.status(root=root, check_id=first.check_id)
        second_status = await service.status(root=root, check_id=second.check_id)
        assert first_status.state is CheckState.INTERRUPTED
        assert second_status.state is CheckState.INTERRUPTED
    finally:
        # 关后查询会重开任务库；结束时再关一次。
        await service.aclose()
