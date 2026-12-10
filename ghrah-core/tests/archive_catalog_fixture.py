"""仅用于归档验证的独立 SQLite 目录，明示正式切换所需的提交边界。"""

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns

from ghrah.agents.action_chain import ActionNode
from ghrah.persistence.action_chain_archive_file import (
    AgentArchive,
    ArchivePublication,
    BlockExtent,
    PreparedArchive,
    prepare_archive,
)
from ghrah.persistence.action_chain_archive_format import ArchiveScope, BlockInfo
from ghrah.persistence.action_chain_archive_wire import ArchiveError
from ghrah.persistence.database import transaction

SCHEMA = """
CREATE TABLE hot (
    agent TEXT, branch TEXT, sequence INTEGER PRIMARY KEY, node_id TEXT UNIQUE, data TEXT
);
CREATE TABLE activity (
    agent TEXT, branch TEXT, version INTEGER, PRIMARY KEY (agent, branch)
);
CREATE TABLE batches (
    agent TEXT, batch TEXT, fingerprint TEXT, published_end INTEGER, index_id TEXT,
    receipt TEXT, PRIMARY KEY (agent, batch)
);
CREATE TABLE blocks (
    agent TEXT, branch TEXT, first INTEGER, last INTEGER, extent TEXT,
    PRIMARY KEY (agent, branch, first)
);
CREATE INDEX hot_owner ON hot(agent, node_id);
CREATE INDEX batches_by_agent_end ON batches(agent, published_end DESC);
"""


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _extent(value: dict) -> BlockExtent:
    info = value.pop("info")
    scope = ArchiveScope(**info.pop("scope"))
    return BlockExtent(BlockInfo(scope, **info), **value)


def _receipt(encoded: str) -> ArchivePublication:
    value = json.loads(encoded)
    return ArchivePublication(**{**value, "blocks": tuple(map(_extent, value["blocks"]))})


class ArchiveCatalog:
    """保存热节点样本和目录，按同一快照读取热、冷节点。"""

    def __init__(self, root: Path, *, create: bool = False):
        self.root = root
        self.files = root / "archive"
        if create:
            root.mkdir()
            self.files.mkdir()
        self.db = sqlite3.connect(root / "catalog.db", isolation_level=None, timeout=10)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        if create:
            self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def insert(self, scope: ArchiveScope, nodes: Sequence[ActionNode]):
        with transaction(self.db):
            self.db.execute(
                "INSERT OR IGNORE INTO activity VALUES (?, ?, 0)", (scope.agent_id, scope.branch_id)
            )
            self.db.executemany(
                "INSERT INTO hot VALUES (?, ?, ?, ?, ?)",
                (
                    (scope.agent_id, row.branch_id, row.sequence, row.node_id, _dump(asdict(row)))
                    for row in nodes
                ),
            )

    def end(self, agent: str) -> int:
        return self.db.execute(
            "SELECT COALESCE(MAX(published_end), 0) FROM batches WHERE agent = ?",
            (agent,),
        ).fetchone()[0]

    def recover(self, agent: str) -> int:
        with AgentArchive(self.files, agent).writer() as writer:
            indexes = self._indexes(agent)
            return writer.recover(self.end(agent), published_indexes=set(indexes))

    def _indexes(self, agent: str) -> list[str]:
        return [
            row[0]
            for row in self.db.execute(
                "SELECT index_id FROM batches WHERE agent = ? ORDER BY published_end DESC", (agent,)
            )
        ]

    def publish(
        self,
        agent: str,
        batch: str,
        groups: Sequence[tuple[ArchiveScope, Sequence[ActionNode]]],
        *,
        expected_activity: dict[str, int] | None = None,
        boundary: Callable[[str], None] | None = None,
        timings: dict[str, int] | None = None,
        prepared: PreparedArchive | None = None,
    ) -> ArchivePublication:
        start = perf_counter_ns()
        if prepared is None:
            prepared = prepare_archive(agent, groups, frame_nodes=2)
        selected = [
            (agent, node.branch_id, node.sequence, node.node_id, _dump(asdict(node)))
            for _, nodes in groups
            for node in nodes
        ]
        fingerprint = sha256()
        for row in sorted(selected, key=lambda row: row[2]):
            fingerprint.update(_dump(row).encode("utf-8") + b"\n")
        digest = fingerprint.hexdigest()
        prepared_at = perf_counter_ns()
        archive = AgentArchive(self.files, agent)
        with archive.writer() as writer:
            previous = self.db.execute(
                "SELECT fingerprint, receipt FROM batches WHERE agent = ? AND batch = ?",
                (agent, batch),
            ).fetchone()
            if previous is not None:
                if previous[0] != digest:
                    raise ArchiveError("同一批次已用于其他节点")
                return _receipt(previous[1])
            end = self.end(agent)
            publication = writer.append(end, prepared)
            if boundary:
                boundary("files_durable")
            before_sql = perf_counter_ns()
            with transaction(self.db):
                sql_acquired = perf_counter_ns()
                self._publish(batch, selected, digest, publication, expected_activity or {})
                if boundary:
                    boundary("before_commit")
            after_sql = perf_counter_ns()
            if boundary:
                boundary("after_commit")
        if timings is not None:
            timings.update(
                prepare_ns=prepared_at - start,
                files_ns=before_sql - prepared_at,
                sql_wait_ns=sql_acquired - before_sql,
                sql_held_ns=after_sql - sql_acquired,
            )
        return publication

    def _publish(self, batch, selected, digest, publication, activity):
        agent = publication.agent_id
        if self.end(agent) != publication.previous_end:
            raise ArchiveError("归档末尾已变化")
        for branch, version in activity.items():
            row = self.db.execute(
                "SELECT version FROM activity WHERE agent = ? AND branch = ?", (agent, branch)
            ).fetchone()
            if row != (version,):
                raise ArchiveError("空闲候选已过期")
        for extent in publication.blocks:
            info = extent.info
            if self.db.execute(
                "SELECT 1 FROM blocks WHERE agent = ? AND branch = ? AND first <= ? AND last >= ?",
                (agent, info.scope.branch_id, info.last, info.first),
            ).fetchone():
                raise ArchiveError("归档块与已发布范围重叠")
            self.db.execute(
                "INSERT INTO blocks VALUES (?, ?, ?, ?, ?)",
                (agent, info.scope.branch_id, info.first, info.last, _dump(asdict(extent))),
            )
        deleted = self.db.executemany(
            "DELETE FROM hot WHERE agent = ? AND branch = ? AND sequence = ? "
            "AND node_id = ? AND data = ?",
            selected,
        )
        if deleted.rowcount != len(selected):
            raise ArchiveError("候选节点已经移除或变更")
        self.db.execute(
            "INSERT INTO batches VALUES (?, ?, ?, ?, ?, ?)",
            (
                agent,
                batch,
                digest,
                publication.published_end,
                publication.index_id,
                _dump(asdict(publication)),
            ),
        )

    def node(self, agent: str, node_id: str, *, session: str | None = None) -> ActionNode | None:
        own_snapshot = not self.db.in_transaction
        if own_snapshot:
            self.db.execute("BEGIN")
        try:
            node = self._node(agent, node_id)
            return node if node is None or session is None or node.session_id == session else None
        finally:
            if own_snapshot:
                self.db.rollback()

    def _node(self, agent, node_id):
        row = self.db.execute(
            "SELECT data FROM hot WHERE agent = ? AND node_id = ?",
            (agent, node_id),
        ).fetchone()
        if row:
            return ActionNode(**json.loads(row[0]))
        archive = AgentArchive(self.files, agent)
        for index_id in self._indexes(agent):
            with archive.open_index(index_id) as index:
                position = index.find(node_id)
            if position is not None:
                row = self.db.execute(
                    """SELECT extent FROM blocks WHERE agent = ? AND branch = ?
                    AND first <= ? AND last >= ?""",
                    (agent, position.branch_id, position.sequence, position.sequence),
                ).fetchone()
                if row is None:
                    raise ArchiveError("已发布索引缺少目标块")
                extent = _extent(json.loads(row[0]))
                return archive.read_node(extent, position, node_id, published_end=self.end(agent))
        return None

    def history(self, agent, session, head, *, before=None, limit=20):
        self.db.execute("BEGIN")
        try:
            visible = []
            while head is not None and len(visible) < limit:
                node = self.node(agent, head, session=session)
                if node is None:
                    raise ArchiveError("所选历史缺少节点")
                if before is None or node.sequence < before:
                    visible.append(node)
                head = node.parent_node_id
            return tuple(visible)
        finally:
            self.db.rollback()
