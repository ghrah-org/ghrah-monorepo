# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""宿主提供的运行目录与执行参数归一化。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ghrah.protocol.ports.execution import WorkingDirectory, WorkingDirectoryError

from ghrah.ability.execution.invocation import OperationCall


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
