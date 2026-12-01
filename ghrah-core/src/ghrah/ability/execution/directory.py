# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""宿主提供的运行目录与执行参数归一化。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ghrah.ability.execution.invocation import OperationCall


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


async def prepare_working_paths(
    directory: WorkingDirectory,
    call: OperationCall,
    *,
    fields: tuple[str, ...],
    schema: Mapping[str, Any],
    ceiling: tuple[str, ...],
    shell: bool = False,
) -> OperationCall:
    """在执行、审批和试算前使用同一规则，把路径参数固定为绝对值。"""
    if not fields:
        return call
    args = dict(call.arguments)
    properties = schema.get("properties", {})
    paths = []
    for field in fields:
        value = args.get(field, properties.get(field, {}).get("default"))
        if value is None and not (shell and field == "working_dir"):
            continue
        if value is not None and not isinstance(value, str):
            raise WorkingDirectoryError(f"Invalid path argument: {field}")
        resolved = directory.resolve(value)
        if call.arguments_prepared and args.get(field) != str(resolved):
            raise WorkingDirectoryError("Prepared path changed before execution")
        args[field] = str(resolved)
        paths.append(resolved)
    await directory.validate(tuple(paths), ceiling)
    return replace(call, arguments=args, arguments_prepared=True)
