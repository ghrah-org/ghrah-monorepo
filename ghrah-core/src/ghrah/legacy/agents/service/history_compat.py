"""原有的连接与执行链构造入口。"""

import sqlite3

from ghrah.legacy.agents.service.action_chain import ActionChains
from ghrah.legacy.agents.service.history.service import HistoryQueries
from ghrah.legacy.persistence.history import SQLiteHistory, SQLitePayloads


class AgentHistory(HistoryQueries):
    """兼容直接传入连接和执行链的已有调用方。"""

    def __init__(self, db: sqlite3.Connection, chains: ActionChains) -> None:
        super().__init__(SQLiteHistory(db, chains.nodes), payloads=SQLitePayloads(db))
