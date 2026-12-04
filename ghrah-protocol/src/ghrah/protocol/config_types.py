# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""与供应商无关的模型调用参数覆盖（纯 DTO）。

放在协议包而不是 Core：Subject 的 Agent/质量检查需要构造调用参数，但不应依赖
Core 的 ``ghrah.types`` 命名空间。Core 侧的 ``ghrah.types.config_types`` 只做
re-export，既有 import 不变。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["ModelOverrides"]


@dataclass
class ModelOverrides:
    """调用者持有的请求参数；None 表示未指定，0/False 保留原值。"""

    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    top_k: int | None = None
    extra_params: dict[str, Any] = field(default_factory=dict)
