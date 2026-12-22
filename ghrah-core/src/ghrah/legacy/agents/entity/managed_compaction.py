"""按完整问答压缩受管轮次历史，保留调用和结果的相对顺序。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HistoryPrefix:
    """标出初始已完成历史与本轮活跃输入的边界。"""

    start: int
    end: int
