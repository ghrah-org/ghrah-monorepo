"""回合执行内部的早期结算信号。"""

from ghrah_core.legacy.communication.records import TurnRecord


class TurnStoppedError(Exception):
    """工具已在事务内完成整轮（例如结束任务），把已结算轮次带回执行器。"""

    def __init__(self, turn: TurnRecord) -> None:
        self.turn = turn
