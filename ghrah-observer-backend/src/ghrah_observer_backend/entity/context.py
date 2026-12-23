# SPDX-License-Identifier: Apache-2.0
"""仅包含宿主核定的身份和登记操作的失败证据。"""

from dataclasses import dataclass
from typing import Literal

type Effect = Literal["EFFECT_OCCURRED", "NO_EFFECT"]


@dataclass(frozen=True, slots=True)
class CallContext:
    """已通过入口授权的发布者身份。管理调用不携带发布者。"""

    publisher: str | None = None
    domain_id: str | None = None


class RegistryError(Exception):
    """在登记提交之前拒绝，当前状态未改变。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RegistryOutputError(Exception):
    """提供方结果有误，不能推断写入一定没有发生。"""

    def __init__(self, effect: Effect | Literal["UNKNOWN"] = "UNKNOWN") -> None:
        super().__init__("Observer 登记结果不符合契约")
        self.effect = effect
