"""兼容已有的 SQLite 迭代历史与工具查询入口。"""

import sqlite3

from ghrah.legacy.agents.service.history import tools
from ghrah.legacy.agents.service.history.iteration import iteration_at as _iteration_at
from ghrah.legacy.persistence.action_chain_nodes import ActionNodes
from ghrah.legacy.persistence.history import SQLiteHistory


def iteration_at(
    db: sqlite3.Connection, turn_id: str, iteration: int, cutoff: int, clipped: bool
) -> dict:
    """按旧签名读取一次逻辑请求。"""
    with SQLiteHistory(db, ActionNodes(db)).snapshot() as reader:
        return _iteration_at(reader, turn_id, iteration, cutoff, clipped)


def calls_at(
    db: sqlite3.Connection,
    turn_id: str,
    cutoff: int,
    *,
    step: int | None = None,
    clipped: bool = False,
) -> list[dict]:
    """按旧签名读取已声明的工具调用。"""
    with SQLiteHistory(db, ActionNodes(db)).snapshot() as reader:
        return tools.calls_at(reader, turn_id, cutoff, step=step, clipped=clipped)
