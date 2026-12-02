"""工具交给 Core 轮次执行器的结算结果。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TurnCompletion:
    """由获授权的工具返回，以当前结果结束轮次。"""

    text: str
