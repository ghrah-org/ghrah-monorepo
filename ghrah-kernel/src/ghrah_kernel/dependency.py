# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""仅在提供者当前处理任务中声明同步等待。独立任务不继承等待关系。"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from weakref import ref

DEPENDENCY = "rpc_dependency_v1"
_current = ContextVar("rpc_handler", default=None)


@contextmanager
def handling(invocation: str) -> Iterator[None]:
    """只在处理函数运行期间绑定内核交付的调用编号。"""
    token = _current.set((ref(asyncio.current_task()), invocation))
    try:
        yield
    finally:
        _current.reset(token)


def synchronous(session: dict) -> dict:
    """未协商时保持原信封。派生任务即使复制了上下文也不是当前等待者。"""
    current = _current.get()
    if session.get(DEPENDENCY) is True and current and current[0]() is asyncio.current_task():
        return {"sync_parent": current[1]}
    return {}
