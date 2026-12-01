# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Shell 能力与宿主隔离执行器之间的进程内契约。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ShellExecution:
    """Shell 进程的结果。隔离启动失败由执行器抛出异常。"""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def success(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass(frozen=True, slots=True)
class ConfinedShellRunner:
    """接收完整 Shell 文本、已解析的 cwd、允许根和排除路径。"""

    execute: Callable[[str, str, tuple[str, ...], tuple[str, ...]], Awaitable[ShellExecution]]
