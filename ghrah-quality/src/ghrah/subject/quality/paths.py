# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质检模块的本地路径判定兼容层。"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["is_subpath"]


def is_subpath(path: str | Path, parent: str | Path) -> bool:
    """判断 ``path`` 是否位于 ``parent`` 之内（含两者相等）。

    先解析符号链接与 ``..`` 再比较，避免用未经规范化的字符串绕过"检查不得写进
    被检查包"的约束；解析失败时退回词法绝对路径比较。
    """

    try:
        child = Path(path).resolve()
        base = Path(parent).resolve()
    except OSError:
        child = Path(os.path.abspath(os.fspath(path)))
        base = Path(os.path.abspath(os.fspath(parent)))
    return child == base or child.is_relative_to(base)
