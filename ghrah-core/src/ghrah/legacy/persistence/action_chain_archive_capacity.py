"""读取节点热预算与 SQL、已发布归档和待清理文件的空间占用。"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ghrah.legacy.persistence.action_chain_archive_file import (
    PACK_FILE,
    AgentArchive,
)
from ghrah.legacy.persistence.database import read_snapshot

_NODE_PAGES = """
SELECT COALESCE(SUM(pgsize), 0) FROM dbstat
WHERE name = 'action_chain_nodes' OR name IN (
    SELECT name FROM sqlite_schema WHERE tbl_name='action_chain_nodes' AND type='index'
)
"""
_NODE_ESTIMATE = """
SELECT COALESCE(SUM(96 + length(CAST(node_id AS BLOB)) + length(CAST(agent_id AS BLOB))
    + length(CAST(branch_id AS BLOB)) + length(CAST(kind AS BLOB))
    + length(CAST(recorded_at AS BLOB)) + COALESCE(length(CAST(parent_node_id AS BLOB)), 0)
    + COALESCE(length(CAST(turn_id AS BLOB)), 0) + COALESCE(length(CAST(instance_id AS BLOB)), 0)
    + COALESCE(length(CAST(call_id AS BLOB)), 0) + COALESCE(length(CAST(tool_name AS BLOB)), 0)
    + COALESCE(length(CAST(error_code AS BLOB)), 0)), 0) FROM action_chain_nodes
"""


@dataclass(frozen=True, slots=True)
class HotNodeBytes:
    """节点表及索引的活页计量，或缺少 dbstat 时的记录估计。"""

    bytes: int
    estimated: bool


@dataclass(frozen=True, slots=True)
class ArchiveCapacity:
    """SQL 空闲页、已发布文件及可清理字节的观测值。"""

    hot: HotNodeBytes
    sqlite_bytes: int
    sqlite_free_bytes: int
    wal_bytes: int
    published_data_bytes: int
    published_index_bytes: int
    archive_allocated_bytes: int
    reclaimable_archive_bytes: int
    missing_published_files: int


def hot_node_bytes(db: sqlite3.Connection) -> HotNodeBytes:
    """优先使用 SQLite dbstat 获取节点表与索引的活页。"""
    try:
        hot = db.execute(_NODE_PAGES).fetchone()[0]
    except sqlite3.OperationalError as exc:
        if "no such table: dbstat" not in str(exc):
            raise
        return HotNodeBytes(db.execute(_NODE_ESTIMATE).fetchone()[0], True)
    return HotNodeBytes(hot, False)


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def archive_capacity(db: sqlite3.Connection) -> ArchiveCapacity:
    """报告当前数据库及相同目录快照认定的归档占用。"""
    filename = db.execute("PRAGMA database_list").fetchone()[2]
    if not filename:
        raise ValueError("归档容量统计需要磁盘数据库")
    database = Path(filename)
    root = database.with_name(database.name + ".archive")
    with read_snapshot(db):
        hot = hot_node_bytes(db)
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        data, index_bytes, actual, reclaimable, missing = 0, 0, 0, 0, 0
        sizes = {}
        if root.is_dir():
            for file in root.glob("*/*"):
                if file.name != PACK_FILE and file.suffix not in (".idx", ".tmp"):
                    continue
                try:
                    stat = file.stat()
                except FileNotFoundError:
                    continue
                sizes[file] = stat.st_size
                allocated = getattr(stat, "st_blocks", None)
                actual += stat.st_size if allocated is None else allocated * 512
        for row in db.execute("""
            SELECT agent_id, MAX(published_end) FROM action_archive_batches GROUP BY agent_id
        """):
            archive = AgentArchive(root, row[0])
            pack = archive.directory / PACK_FILE
            remaining = sizes.pop(pack, 0) - row[1]
            missing += remaining < 0
            data += row[1]
            reclaimable += max(0, remaining)
        for agent_id, index_id in db.execute(
            "SELECT agent_id, index_id FROM action_archive_indexes"
        ):
            index = AgentArchive(root, agent_id).directory / f"{index_id}.idx"
            if index in sizes:
                index_bytes += sizes.pop(index)
            else:
                missing += 1
        reclaimable += sum(sizes.values())
    return ArchiveCapacity(
        hot,
        _file_size(database),
        free * page_size,
        _file_size(Path(f"{database}-wal")),
        data,
        index_bytes,
        actual,
        reclaimable,
        missing,
    )
