# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立 worker：扫描任务库、认领遗留任务、自己执行完。"""

from __future__ import annotations

import os

from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.models import CheckState, CheckStatus, utc_now
from ghrah.subject.quality.store import CheckStore, host_name
from ghrah.subject.quality.task import build_task
from ghrah.subject.quality.worker import QualityWorker, main

from .domain_helpers import all_pass_items, make_package

_STALE = "2020-01-01T00:00:00Z"


def _seed(
    tmp_path,
    *,
    state: CheckState,
    heartbeat: str | None = _STALE,
    attempts: int = 0,
    owner_pid: int = 999_999,
    owner_host: str | None = None,
):
    """造一条"上一个进程留下的"任务行。"""

    package = make_package(tmp_path / "pkg")
    task, facts = build_task(package=package)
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


def _state_of(tmp_path, check_id: str) -> CheckStatus:
    store = CheckStore(tmp_path / "checks")
    try:
        return store.read_status(check_id)
    finally:
        store.close()


def _worker(tmp_path, **kwargs) -> QualityWorker:
    kwargs.setdefault("engine_factory", lambda task, store: FakeEngine(all_pass_items()))
    return QualityWorker(root=tmp_path / "checks", **kwargs)


async def test_worker_resumes_crashed_task(tmp_path):
    """崩溃留下的 running 行会被 worker 认领并跑完。"""

    task = _seed(
        tmp_path,
        state=CheckState.RUNNING,
        owner_host=host_name(),
    )
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 1
    status = _state_of(tmp_path, task.check_id)
    assert status.state is CheckState.DONE
    assert status.attempts == 1


async def test_worker_does_not_steal_a_live_task(tmp_path):
    """同机持有者进程还活着、心跳也新鲜时，worker 不抢。"""

    task = _seed(
        tmp_path,
        state=CheckState.RUNNING,
        heartbeat=utc_now(),
        owner_pid=os.getpid(),
        owner_host=host_name(),
    )
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 0
    assert _state_of(tmp_path, task.check_id).state is CheckState.RUNNING


async def test_worker_resumes_interrupted_task(tmp_path):
    """优雅关闭留下的 interrupted 任务，worker 默认接着跑。"""

    task = _seed(
        tmp_path,
        state=CheckState.INTERRUPTED,
        heartbeat=None,
    )
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 1
    status = _state_of(tmp_path, task.check_id)
    assert status.state is CheckState.DONE
    assert status.attempts == 1


async def test_worker_can_ignore_interrupted(tmp_path):
    """关掉接管开关后，interrupted 保持原状。"""

    task = _seed(tmp_path, state=CheckState.INTERRUPTED, heartbeat=None)
    worker = _worker(tmp_path, include_interrupted=False)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 0
    assert _state_of(tmp_path, task.check_id).state is CheckState.INTERRUPTED


async def test_worker_never_touches_pending_tasks(tmp_path):
    """pending 是"等用户点启动"，worker 不能替用户启动。"""

    task = _seed(tmp_path, state=CheckState.PENDING, heartbeat=None)
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 0
    assert _state_of(tmp_path, task.check_id).state is CheckState.PENDING


async def test_worker_never_touches_failed_tasks(tmp_path):
    """failed 是终态，worker 不重试。"""

    task = _seed(tmp_path, state=CheckState.FAILED, heartbeat=None, attempts=1)
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 0
    assert _state_of(tmp_path, task.check_id).state is CheckState.FAILED


async def test_worker_on_empty_root_claims_nothing(tmp_path):
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 0


async def test_worker_gives_up_after_max_attempts(tmp_path):
    """超过重跑上限的任务由 worker 判失败，不再执行。"""

    task = _seed(tmp_path, state=CheckState.RUNNING, attempts=2)
    worker = _worker(tmp_path)
    try:
        claimed = await worker.run_once()
    finally:
        await worker.aclose()

    assert claimed == 0
    status = _state_of(tmp_path, task.check_id)
    assert status.state is CheckState.FAILED
    assert status.error is not None
    assert status.error.code == "recovered_attempts_exceeded"


def test_cli_rejects_relative_root():
    assert main(["--root", "relative/path"]) == 2


def test_cli_once_on_empty_root(tmp_path):
    assert main(["--root", str(tmp_path / "checks"), "--once", "--log-level", "ERROR"]) == 0
