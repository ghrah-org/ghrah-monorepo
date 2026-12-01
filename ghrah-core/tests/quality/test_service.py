# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务门面：create / status / result / list 与生命周期。"""

from __future__ import annotations

import asyncio
import os

import pytest
from quality_helpers import all_pass_items, failing_item, make_package

import ghrah.quality.service as service_module
from ghrah.quality.engine.fake import FakeEngine
from ghrah.quality.errors import (
    QualityNotFoundError,
    QualityNotReadyError,
    QualityRequestError,
    QualityUnavailableError,
)
from ghrah.quality.models import (
    CheckState,
    CheckStatus,
    ItemStatus,
    Severity,
    StaticItem,
    Verdict,
    utc_now,
)
from ghrah.quality.service import QualityCheckService, QualityCheckSettings
from ghrah.quality.store import CheckStore, host_name
from ghrah.quality.task import build_task

_TERMINAL = {CheckState.DONE, CheckState.FAILED, CheckState.INTERRUPTED}


def _service(items: list[StaticItem]) -> QualityCheckService:
    return QualityCheckService(engine_factory=lambda task, store: FakeEngine(items))


async def _wait(service: QualityCheckService, root, check_id: str, timeout: float = 5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        status = await service.status(root=root, check_id=check_id)
        if status.state in _TERMINAL:
            return status
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"任务未在 {timeout}s 内结束: {status.state}")
        await asyncio.sleep(0.01)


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


async def test_high_failure_lands_in_report(tmp_path):
    package = make_package(tmp_path / "pkg")
    items = all_pass_items()
    items[0] = failing_item("S1", severity=Severity.HIGH, detail="frontmatter 与声明不一致")
    service = _service(items)
    try:
        handle = await service.create(root=tmp_path / "checks", package=package)
        await _wait(service, tmp_path / "checks", handle.check_id)
        report = await service.result(root=tmp_path / "checks", check_id=handle.check_id)
        assert report.verdict is Verdict.REJECT
        assert report.admissible_for_evolution is False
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
    CheckStore(root).create(task, facts)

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

    status = await service.status(root=root, check_id=handle.check_id)
    assert status.state is CheckState.INTERRUPTED


async def test_progress_is_visible_while_running(tmp_path):
    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    gate = asyncio.Event()
    seen: list[object] = []

    class SlowEngine:
        async def run(self, *, task, facts, budget, on_event=None):
            if on_event is not None:
                from ghrah.quality.engine.base import EngineEvent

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


_STALE = "2020-01-01T00:00:00Z"


def _seed_crashed_task(
    tmp_path,
    *,
    check_id: str,
    state: CheckState,
    attempts: int = 0,
    heartbeat: str = _STALE,
    owner_pid: int = 999_999,
    owner_host: str | None = None,
):
    """造一条"上一个进程留下的"任务行。"""

    package = make_package(tmp_path / "pkg")
    task, facts = build_task(package=package, check_id=check_id)
    store = CheckStore(tmp_path / "checks")
    try:
        store.create(task, facts)
        store.write_status(
            CheckStatus(
                check_id=task.check_id,
                state=state,
                created_at=task.created_at,
                started_at=heartbeat,
                heartbeat_at=heartbeat,
                owner_pid=owner_pid,
                owner_host=owner_host,
                attempts=attempts,
            )
        )
    finally:
        store.close()
    return task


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

    first_status = await service.status(root=root, check_id=first.check_id)
    second_status = await service.status(root=root, check_id=second.check_id)
    assert first_status.state is CheckState.INTERRUPTED
    assert second_status.state is CheckState.INTERRUPTED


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


async def test_retry_gives_up_after_max_attempts(tmp_path):
    """重试次数用尽后拒绝再启动，并保持 failed。"""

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

        await service.start(root=root, check_id=handle.check_id)
        second = await _wait(service, root, handle.check_id)
        assert second.state is CheckState.FAILED
        assert second.attempts == 1

        with pytest.raises(QualityNotReadyError, match="重试次数已用尽"):
            await service.start(root=root, check_id=handle.check_id)
    finally:
        await service.aclose()


async def _wait_state(
    service: QualityCheckService, root, check_id: str, state: CheckState, timeout: float = 5.0
) -> CheckStatus:
    """等到任务进入指定状态（并发闸门后面的 running 不是立刻可见）。"""

    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        status = await service.status(root=root, check_id=check_id)
        if status.state is state:
            return status
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"任务未进入 {state}: {status.state}")
        await asyncio.sleep(0.01)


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


async def test_cancelled_task_can_be_retried(tmp_path):
    """结束掉的任务也能从头重试（同一个 check_id）。"""

    package = make_package(tmp_path / "pkg")
    root = tmp_path / "checks"
    calls = {"count": 0}

    class OnceBlocking:
        async def run(self, *, task, facts, budget, on_event=None):
            calls["count"] += 1
            if calls["count"] == 1:
                await asyncio.Event().wait()
            return await FakeEngine(all_pass_items()).run(
                task=task, facts=facts, budget=budget, on_event=on_event
            )

    service = QualityCheckService(engine_factory=lambda task, store: OnceBlocking())
    try:
        handle = await service.create(root=root, package=package)
        await _wait_state(service, root, handle.check_id, CheckState.RUNNING)
        cancelled = await service.cancel(root=root, check_id=handle.check_id)
        assert cancelled.state is CheckState.CANCELLED

        started = await service.start(root=root, check_id=handle.check_id)
        assert started.state in {CheckState.QUEUED, CheckState.RUNNING}
        done = await _wait(service, root, handle.check_id)
        assert done.state is CheckState.DONE
        assert calls["count"] == 2
    finally:
        await service.aclose()
