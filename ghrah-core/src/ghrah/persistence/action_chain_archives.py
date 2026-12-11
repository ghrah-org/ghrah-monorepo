"""ActionChain 的显式封存、原子目录发布及冷热寻址。"""

import logging
import sqlite3
from pathlib import Path

from ghrah.errors import CoreError
from ghrah.validation import identifier

from .action_chain_archive_capacity import ArchiveCapacity, archive_capacity
from .action_chain_archive_file import (
    AgentArchive,
    ArchivePublication,
    BlockExtent,
    prepare_archive,
    sync_archive_directory,
)
from .action_chain_archive_format import BLOCK_NODES, ArchiveScope, BlockInfo
from .action_chain_archive_index import NodePosition
from .action_chain_archive_indexes import MAX_AGENT_INDEXES, ArchiveIndexes
from .action_chain_archive_receipts import publish_model_receipts
from .action_chain_archive_wire import ArchiveError
from .action_chain_record import ActionNode
from .database import read_snapshot, transaction

_logger = logging.getLogger(__name__)
_ACTIVE_BRANCH = """
SELECT 1 FROM deliveries WHERE branch_id = ?
    AND state IN ('pending', 'processing', 'paused', 'resume_queued')
UNION ALL SELECT 1 FROM branch_compaction_requests WHERE branch_id = ?
    AND state IN ('queued', 'running')
UNION ALL SELECT 1 FROM context_requests WHERE agent_id = ? AND state = 'running'
LIMIT 1
"""


ARCHIVABLE_NODE = """n.kind NOT IN ('root','configuration_changed','summary_adopted')
    AND NOT EXISTS (SELECT 1 FROM turn_pauses p WHERE p.head_node_id=n.node_id)"""


def _extent(row: sqlite3.Row) -> BlockExtent:
    scope = ArchiveScope(row["agent_id"], row["session_id"], row["branch_id"])
    info = BlockInfo(
        scope, row["first_sequence"], row["last_sequence"], row["node_count"], row["parent_node_id"]
    )
    return BlockExtent(info, row["byte_offset"], row["byte_length"], row["digest"])


class ActionArchives:
    """以 Core 数据库的发布目录为权威，用一组 Agent 专有归档文件保存冷节点。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        self.indexes = ArchiveIndexes(db)

    def capacity(self) -> ArchiveCapacity:
        """读取当前热页、归档和待回收文件的占用。"""
        return archive_capacity(self._db)

    def _root(self) -> Path:
        filename = self._db.execute("PRAGMA database_list").fetchone()[2]
        if not filename:
            raise ArchiveError("节点归档需要 Core 磁盘数据库")
        database = Path(filename)
        return database.with_name(database.name + ".archive")

    def has_session(self, session_id: str) -> bool:
        """判断该会话是否已有发布的冷节点。"""
        return (
            self._db.execute(
                "SELECT 1 FROM action_archive_blocks WHERE session_id=? LIMIT 1", (session_id,)
            ).fetchone()
            is not None
        )

    def _location(
        self, session_id: str, node_id: str
    ) -> tuple[AgentArchive, int, BlockExtent, NodePosition] | None:
        session = self._db.execute(
            "SELECT agent_id FROM sessions WHERE session_id=?",
            (session_id,),
        ).fetchone()
        if session is None or not self.has_session(session_id):
            return None
        agent_id = session[0]
        archive = AgentArchive(self._root(), agent_id)
        for index_id in self.indexes.ids(agent_id):
            with archive.open_index(index_id) as index:
                position = index.find(node_id)
            if position is None:
                continue
            row = self._db.execute(
                """
                SELECT * FROM action_archive_blocks
                WHERE agent_id=? AND branch_id=? AND first_sequence <= ?
                ORDER BY first_sequence DESC LIMIT 1
            """,
                (agent_id, position.branch_id, position.sequence),
            ).fetchone()
            if row is None or row["last_sequence"] < position.sequence:
                raise ArchiveError(f"{agent_id} 的归档索引 {index_id} 缺少节点 {node_id} 的区间")
            if row["session_id"] != session_id:
                return None
            return archive, self._end(agent_id), _extent(row), position
        return None

    def node(self, session_id: str, node_id: str) -> ActionNode | None:
        """在该会话的已发布目录中精确查找原节点。"""
        location = self._location(session_id, node_id)
        if location is None:
            return None
        archive, end, extent, position = location
        return archive.read_node(extent, position, node_id, published_end=end)

    def path(self, session_id: str, head: str, limit: int) -> tuple[ActionNode, ...]:
        """读一个冷块内从指定节点向前的可见前缀。"""
        location = self._location(session_id, head)
        if location is None:
            return ()
        archive, end, extent, position = location
        with archive.open_block(extent, published_end=end) as block:
            nodes = block.history(before=position.sequence + 1, limit=limit)
            if not nodes or (nodes[0].node_id, nodes[0].sequence) != (head, position.sequence):
                raise ArchiveError("归档索引指向的父链节点不符")
            return nodes

    def _end(self, agent_id: str) -> int:
        return self._db.execute(
            "SELECT COALESCE(MAX(published_end),0) FROM action_archive_batches WHERE agent_id=?",
            (agent_id,),
        ).fetchone()[0]

    def backfill_model_receipts(self) -> None:
        """升级时从已发布冷块还原模型回执索引，保留已整并的归档索引。"""
        for row in self._db.execute(
            """SELECT blocks.*, batches.published_end FROM action_archive_blocks blocks
               JOIN action_archive_batches batches USING (agent_id, request_id)
               ORDER BY blocks.agent_id, blocks.byte_offset"""
        ):
            extent = _extent(row)
            archive = AgentArchive(self._root(), row["agent_id"])
            with archive.open_block(extent, published_end=row["published_end"]) as block:
                publish_model_receipts(
                    self._db, block.history(before=extent.info.last + 1, limit=extent.info.count)
                )

    def compact_indexes(self, agent_id: str) -> bool:
        """整并一个 Agent 的一组已发布索引。"""
        return self.indexes.compact(AgentArchive(self._root(), agent_id))

    def recover(self) -> None:
        """重开 Core 时逐 Agent 对齐追加尾部和已发布索引。"""
        published = self._db.execute(
            "SELECT DISTINCT agent_id FROM action_archive_batches"
        ).fetchall()
        if not published:
            filename = self._db.execute("PRAGMA database_list").fetchone()[2]
            if not filename or not self._root().is_dir():
                return
        root = self._root()
        if not root.is_dir():
            if published:
                _logger.error("ActionChain 已发布归档目录缺失：%s", root)
            return
        published_ids = {row[0] for row in published}
        for (agent_id,) in self._db.execute("SELECT agent_id FROM agents").fetchall():
            archive = AgentArchive(root, agent_id)
            if agent_id not in published_ids and not archive.directory.is_dir():
                continue
            try:
                with archive.writer() as writer:
                    writer.recover(
                        self._end(agent_id), published_indexes=self.indexes.ids(agent_id)
                    )
            except ArchiveError, OSError:
                _logger.exception("无法恢复 Agent %s 的 ActionChain 归档", agent_id)

    def _request(
        self, scope: ArchiveScope, request_id: str, keep_recent: int
    ) -> ArchivePublication | None:
        row = self._db.execute(
            "SELECT * FROM action_archive_batches WHERE agent_id=? AND request_id=?",
            (scope.agent_id, request_id),
        ).fetchone()
        if row is None:
            return None
        if (row["session_id"], row["branch_id"], row["keep_recent"]) != (
            scope.session_id,
            scope.branch_id,
            keep_recent,
        ):
            raise CoreError("IDEMPOTENCY_CONFLICT", "归档请求已用于不同的分支或保留窗口")
        blocks = self._db.execute(
            "SELECT * FROM action_archive_blocks WHERE agent_id=? AND request_id=? "
            "ORDER BY byte_offset",
            (scope.agent_id, request_id),
        )
        return ArchivePublication(
            scope.agent_id,
            row["previous_end"],
            row["published_end"],
            row["index_id"],
            tuple(_extent(block) for block in blocks),
        )

    def _head(self, scope: ArchiveScope) -> str | None:
        branch = self._db.execute(
            """
            SELECT b.head_node_id FROM action_chain_branches b JOIN sessions s USING (session_id)
            WHERE s.agent_id=? AND s.session_id=? AND b.branch_id=?
        """,
            (scope.agent_id, scope.session_id, scope.branch_id),
        ).fetchone()
        if branch is None:
            raise CoreError("BRANCH_NOT_FOUND", "归档分支不存在")
        return branch[0]

    def _eligible(
        self, scope: ArchiveScope, keep_recent: int
    ) -> tuple[str | None, list[tuple[ArchiveScope, list[ActionNode]]]]:
        head = self._head(scope)
        if (
            head is None
            or self._db.execute(
                _ACTIVE_BRANCH, (scope.branch_id, scope.branch_id, scope.agent_id)
            ).fetchone()
        ):
            return head, []
        ceiling = 2**63 - 1
        if keep_recent:
            boundary = self._db.execute(
                """
                SELECT sequence FROM action_chain_nodes WHERE branch_id=?
                ORDER BY sequence DESC LIMIT 1 OFFSET ?
            """,
                (scope.branch_id, keep_recent - 1),
            ).fetchone()
            if boundary is None:
                return head, []
            ceiling = boundary[0] - 1
        rows = self._db.execute(
            """
            SELECT n.* FROM action_chain_nodes n WHERE n.branch_id=? AND n.sequence <= ?
                AND n.kind NOT IN ('root','configuration_changed','summary_adopted')
                AND NOT EXISTS (SELECT 1 FROM turn_pauses p WHERE p.head_node_id=n.node_id)
            ORDER BY n.sequence LIMIT ?
        """,
            (scope.branch_id, ceiling, BLOCK_NODES),
        )
        groups: list[tuple[ArchiveScope, list[ActionNode]]] = []
        previous = None
        for row in rows:
            node = ActionNode(**row)
            if not groups or node.parent_node_id != previous:
                groups.append((scope, []))
            groups[-1][1].append(node)
            previous = node.node_id
        return head, groups

    def seal_branch(
        self,
        agent_id: str,
        session_id: str,
        branch_id: str,
        request_id: str,
        *,
        keep_recent: int = 0,
    ) -> ArchivePublication | None:
        """显式封存一个空闲分支的有界已结算前缀，重复请求读回原回执。"""
        identifier(request_id, "归档请求标识")
        if self._db.in_transaction:
            raise RuntimeError("ActionChain 封存必须在现有 SQL 事务之外")
        if type(keep_recent) is not int or not 0 <= keep_recent <= 2**31 - 1:
            raise CoreError("INVALID_ARGUMENT", "保留的热节点数无效")
        scope = ArchiveScope(agent_id, session_id, branch_id)
        with read_snapshot(self._db):
            replay = self._request(scope, request_id, keep_recent)
            if replay is not None:
                return replay
            head, groups = self._eligible(scope, keep_recent)
        if not groups:
            return None
        prepared = prepare_archive(agent_id, groups)
        root = self._root()
        root.mkdir(exist_ok=True)
        sync_archive_directory(root.parent)
        archive = AgentArchive(root, agent_id)
        with archive.writer() as writer:
            replay = self._request(scope, request_id, keep_recent)
            if replay is not None:
                return replay
            end = self._end(agent_id)
            if len(self.indexes.ids(agent_id)) >= MAX_AGENT_INDEXES and not self.indexes.compact(
                archive, writer=writer
            ):
                raise CoreError("ARCHIVE_INDEX_LIMIT", "该 Agent 已达到归档索引文件上限")
            try:
                publication = writer.append(end, prepared)
                with transaction(self._db):
                    if (head, groups) != self._eligible(scope, keep_recent) or end != self._end(
                        agent_id
                    ):
                        raise CoreError("ARCHIVE_STALE", "归档期间候选或分支状态已变化")
                    self._publish(scope, request_id, keep_recent, publication, groups)
            except BaseException:
                # 无论是回滚还是提交结果未知，依据 SQL 重新核定文件可见末尾。
                try:
                    writer.recover(self._end(agent_id))
                except ArchiveError, OSError, sqlite3.Error:
                    _logger.exception("无法清理 Agent %s 的未发布归档", agent_id)
                raise
        return publication

    def _publish(
        self,
        scope: ArchiveScope,
        request_id: str,
        keep_recent: int,
        receipt: ArchivePublication,
        groups: list[tuple[ArchiveScope, list[ActionNode]]],
    ) -> None:
        self._db.execute(
            "INSERT INTO action_archive_batches VALUES (?,?,?,?,?,?,?,?)",
            (
                scope.agent_id,
                request_id,
                scope.session_id,
                scope.branch_id,
                keep_recent,
                receipt.previous_end,
                receipt.published_end,
                receipt.index_id,
            ),
        )
        self.indexes.add(
            scope.agent_id, receipt.index_id, 0, sum(extent.info.count for extent in receipt.blocks)
        )
        for extent in receipt.blocks:
            info = extent.info
            if self._db.execute(
                """
                SELECT 1 FROM action_archive_blocks WHERE agent_id=? AND branch_id=?
                    AND first_sequence <= ? AND last_sequence >= ? LIMIT 1
            """,
                (scope.agent_id, scope.branch_id, info.last, info.first),
            ).fetchone():
                raise CoreError("ARCHIVE_STALE", "已发布归档区间与当前候选重叠")
            self._db.execute(
                "INSERT INTO action_archive_blocks VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    scope.agent_id,
                    request_id,
                    scope.session_id,
                    scope.branch_id,
                    info.first,
                    info.last,
                    info.count,
                    info.parent_node_id,
                    extent.offset,
                    extent.length,
                    extent.digest,
                ),
            )
        nodes = [node for _, rows in groups for node in rows]
        publish_model_receipts(self._db, nodes)
        self._db.executemany(
            "INSERT INTO action_archive_turn_ends VALUES (?, ?)",
            ((node.turn_id, node.node_id) for node in nodes if node.kind == "turn_completed"),
        )
        deleted = self._db.executemany(
            "DELETE FROM action_chain_nodes WHERE session_id=? AND branch_id=? AND node_id=?",
            ((node.session_id, node.branch_id, node.node_id) for node in nodes),
        )
        if deleted.rowcount != len(nodes):
            raise CoreError("ARCHIVE_STALE", "归档候选已发生变化")
