# SPDX-License-Identifier: Apache-2.0
"""Observer 自有动作。"""

from enum import StrEnum, unique


@unique
class Action(StrEnum):
    """业务构件的动作不在此枚举内。"""

    REGISTER = "register"
    READY = "ready"
    ADMIT = "admit"
    WITHDRAW = "withdraw"
