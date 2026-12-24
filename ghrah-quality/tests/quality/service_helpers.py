# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务测试共用的等待、任务构造与崩溃现场种子。"""

from __future__ import annotations

import asyncio

from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.models import (
    CheckState,
    CheckStatus,
    StaticItem,
)
from ghrah.subject.quality.service import QualityCheckService
from ghrah.subject.quality.store import CheckStore
from ghrah.subject.quality.task import build_task

from .domain_helpers import make_package

_TERMINAL = {CheckState.DONE, CheckState.FAILED, CheckState.INTERRUPTED}
_STALE = "2020-01-01T00:00:00Z"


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
