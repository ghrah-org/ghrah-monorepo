# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Core 在审查和执行之间传递的 Shell 授权事实。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah.protocol.ports.execution import ConfinedShellRunner, ShellExecution

__all__ = ["ConfinedShellRunner", "ShellAuthorization", "ShellExecution", "ShellGrant"]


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
