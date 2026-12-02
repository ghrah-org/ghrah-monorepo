# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Core 与执行宿主之间的进程内契约。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path


class WorkingDirectoryError(ValueError):
    """调用缺少可信目录，或路径越出当前范围。"""


@dataclass(frozen=True)
class WorkingDirectory:
    """启动时解析的位置。宿主在每次效果前核对其当前有效性。"""

    path: Path | None
    verify: Callable[[tuple[Path, ...]], Awaitable[None]]

    def resolve(self, value: str | None = None) -> Path:
        """处理省略目录、相对路径和单次绝对覆盖。"""
        if self.path is None:
            raise WorkingDirectoryError("Agent working directory is unavailable")
        try:
            return (self.path / (value or ".")).resolve()
        except (OSError, RuntimeError, ValueError) as error:
            raise WorkingDirectoryError("Invalid working path") from error

    async def validate(self, paths: tuple[Path, ...], ceiling: tuple[str, ...]) -> None:
        """在效果前查验宿主边界和部署上限。"""
        await self.verify(paths)
        roots = tuple(Path(root) for root in ceiling)
        if any(not any(path.is_relative_to(root) for root in roots) for path in paths):
            raise WorkingDirectoryError("Path is outside the deployment filesystem roots")


@dataclass(frozen=True, slots=True)
class ShellExecution:
    """Shell 进程的结果。隔离启动失败由执行器抛出异常。"""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def success(self) -> bool:
        """进程在时限内以状态码零退出。"""
        return self.exit_code == 0 and not self.timed_out


@dataclass(frozen=True, slots=True)
class ConfinedShellRunner:
    """接收完整 Shell 文本、已解析的 cwd、读写根和排除路径。"""

    execute: Callable[
        [str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], Awaitable[ShellExecution]
    ]
