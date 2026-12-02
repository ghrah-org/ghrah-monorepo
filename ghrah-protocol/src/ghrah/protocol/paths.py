# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Core 和执行宿主共用的本地路径范围计算。"""

from __future__ import annotations

import os
from pathlib import Path


def is_subpath(path: str | Path, parent: str | Path) -> bool:
    """解析符号链接后，判断路径是否等于父目录或位于父目录下。"""
    path_resolved = Path(os.path.normcase(Path(path).resolve()))
    parent_resolved = Path(os.path.normcase(Path(parent).resolve()))
    return path_resolved.is_relative_to(parent_resolved)


def intersect_roots(grant: tuple[str, ...], ceiling: tuple[str, ...]) -> tuple[str, ...]:
    """按目录包含关系取较窄的根，去重并排序。

    空包络表示未声明上限，此时直接使用授予根。
    """
    if not ceiling:
        return tuple(sorted(set(grant)))
    if not grant:
        return ()
    effective: set[str] = set()
    for granted in grant:
        for bound in ceiling:
            if is_subpath(granted, bound):
                effective.add(granted)
            elif is_subpath(bound, granted):
                effective.add(bound)
    return tuple(sorted(effective))
