"""从截止位置内的事件、消费与等待记录重建轮次。"""

from dataclasses import asdict

from ghrah.legacy.errors import CoreError

from .ports import TurnReader
from .scope import TurnScope
from .tools import calls_at


def turn_at(reader: TurnReader, scope: TurnScope) -> dict:
    """按轮次实际消费的顺序列出迭代、消息、等待与工具。"""
    turn_id = scope.turn_id
    end = scope.visible_through
    last = reader.progress(turn_id, end)
    if last is None:
        raise CoreError("HISTORY_UNAVAILABLE", "缺少轮次进度事件")
    status = last.kind.removeprefix("turn_")
    if status in ("started", "resumed"):
        status = "processing"
    return {
        **asdict(scope),
        "state": "clipped" if scope.clipped else status,
        "progress": asdict(last),
        "iterations": [asdict(i) for i in reader.iterations(turn_id, end)],
        "consumptions": [asdict(c) for c in reader.consumptions(turn_id, end)],
        "waits": [asdict(w) for w in reader.waits(turn_id, end)],
        "tools": calls_at(reader, turn_id, end, clipped=scope.clipped),
    }
