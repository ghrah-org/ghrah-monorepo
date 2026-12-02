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
class ShellGrant:
    """隔离 Shell 在运行代次内使用的关系修订和文件根。"""

    instance_id: str
    revision: int
    read_roots: tuple[str, ...]
    write_roots: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ShellAuthorization:
    """受信审查固定的策略修订，以及该模式是否可使用已有写根。"""

    policy_revision: int
    may_write: bool


@dataclass(frozen=True, slots=True)
class ConfinedShellRunner:
    """接收完整 Shell 文本、已解析的 cwd、读写根和排除路径。"""

    execute: Callable[
        [str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], Awaitable[ShellExecution]
    ]
