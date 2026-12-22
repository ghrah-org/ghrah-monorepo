"""按 Agent 整并已发布索引，批次回执和归档数据保持原位置。"""

import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass

from ghrah.legacy.persistence.action_chain_archive_file import (
    AgentArchive,
    ArchiveWriter,
)
from ghrah.legacy.persistence.action_chain_archive_index import (
    MAX_INDEX_ENTRIES,
    NodePosition,
    encode_index,
)
from ghrah.legacy.persistence.action_chain_archive_wire import ArchiveError
from ghrah.legacy.persistence.database import transaction

MAX_AGENT_INDEXES = 64
_FAN_IN = 4


@dataclass(frozen=True, slots=True)
class _Index:
    index_id: str
    level: int
    count: int


class ArchiveIndexes:
    """维护 SQL 中当前可查的索引文件集合。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def ids(self, agent_id: str) -> tuple[str, ...]:
        """按查找顺序返回 Agent 的已发布索引。"""
        return tuple(
            row[0]
            for row in self._db.execute(
                "SELECT index_id FROM action_archive_indexes WHERE agent_id=? "
                "ORDER BY level, index_id",
                (agent_id,),
            )
        )

    def add(self, agent_id: str, index_id: str, level: int, count: int) -> None:
        """在调用方的发布事务中登记新索引。"""
        self._db.execute(
            "INSERT INTO action_archive_indexes VALUES (?,?,?,?)",
            (agent_id, index_id, level, count),
        )

    def candidates(self, after: str, limit: int) -> list[str]:
        """查找可能有整并工作的 Agent，超过末尾后循环。"""
        return [
            row[0]
            for row in self._db.execute(
                """
                SELECT agent_id FROM action_archive_indexes GROUP BY agent_id
                HAVING COUNT(*) >= ? AND SUM(entry_count < ?) >= 2
                ORDER BY agent_id <= ?, agent_id LIMIT ?
                """,
                (_FAN_IN, MAX_INDEX_ENTRIES, after, limit),
            )
        ]

    def _inputs(self, agent_id: str) -> list[_Index]:
        indexes = [
            _Index(*row)
            for row in self._db.execute(
                "SELECT index_id, level, entry_count FROM action_archive_indexes WHERE agent_id=? "
                "ORDER BY level, entry_count, index_id",
                (agent_id,),
            )
        ]
        for start in range(len(indexes) - _FAN_IN + 1):
            group = indexes[start : start + _FAN_IN]
            if (
                group[0].level == group[-1].level
                and sum(item.count for item in group) <= MAX_INDEX_ENTRIES
            ):
                return group
        if len(indexes) >= MAX_AGENT_INDEXES:
            smallest = sorted(indexes, key=lambda item: item.count)[:2]
            if sum(item.count for item in smallest) <= MAX_INDEX_ENTRIES:
                return smallest
        return []

    def _entries(
        self, archive: AgentArchive, indexes: list[_Index]
    ) -> Iterator[tuple[str, NodePosition]]:
        for item in indexes:
            count = 0
            with archive.open_index(item.index_id) as reader:
                for entry in reader.entries():
                    count += 1
                    yield entry
            if count != item.count:
                raise ArchiveError(f"归档索引 {item.index_id} 与目录条目数不符")

    def compact(self, archive: AgentArchive, *, writer: ArchiveWriter | None = None) -> bool:
        """同步新文件并替换当前目录，留存旧文件供既有读快照使用。"""
        if self._db.in_transaction:
            raise RuntimeError("ActionChain 索引整并必须在 SQL 事务之外")
        if writer is None and not self._inputs(archive.agent_id):
            return False
        with ExitStack() as resources:
            if writer is None:
                writer = resources.enter_context(archive.writer())
            inputs = self._inputs(archive.agent_id)
            if not inputs:
                return False
            data = encode_index(archive.agent_id, self._entries(archive, inputs))
            index_id = writer.install_index(data)
            with transaction(self._db):
                removed = self._db.executemany(
                    "DELETE FROM action_archive_indexes WHERE agent_id=? AND index_id=?",
                    ((archive.agent_id, item.index_id) for item in inputs),
                )
                if removed.rowcount != len(inputs):
                    raise ArchiveError("待整并的归档索引目录已变化")
                self.add(
                    archive.agent_id,
                    index_id,
                    max(item.level for item in inputs) + 1,
                    sum(item.count for item in inputs),
                )
            return True
