# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""路由层的错误族。

参数错误继承 ``ValueError``，使既有传输映射保持兼容；契约装配错误继承
``RuntimeError``，表示代码/清单不一致，应在启动时直接失败。
"""

from __future__ import annotations

__all__ = [
    "EvolutionContractError",
    "InvalidActionError",
    "InvalidArgumentsError",
    "RouteNotRegisteredError",
]


class EvolutionContractError(RuntimeError):
    """VO、路由或声明契约不一致（属于实现缺陷，启动/装配时失败）。"""


class InvalidActionError(ValueError):
    """动作名不在模块的 Action 清单中。"""


class RouteNotRegisteredError(ValueError):
    """动作合法但没有登记路由行。"""


class InvalidArgumentsError(ValueError):
    """入参与 DTO 声明不符：未知字段、缺字段、类型或取值非法。"""
