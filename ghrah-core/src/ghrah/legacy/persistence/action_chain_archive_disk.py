"""在 Core 停机窗口内验证备份、压整 SQLite 并释放过期归档索引。"""

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from ghrah.legacy.persistence.action_chain_archive_capacity import (
    ArchiveCapacity,
    archive_capacity,
)
from ghrah.legacy.persistence.action_chain_archive_file import (
    PACK_FILE,
    AgentArchive,
    sync_archive_directory,
)
from ghrah.legacy.persistence.action_chain_archive_indexes import ArchiveIndexes
from ghrah.legacy.persistence.action_chain_archive_wire import ArchiveError
from ghrah.legacy.persistence.database import (
    APPLICATION_ID,
    lock_database,
)
from ghrah.legacy.persistence.schema import SCHEMA_VERSION

_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class ArchiveDiskResult:
    """离线压整前后占用及可直接用于恢复的备份数据库。"""

    backup_database: Path
    before: ArchiveCapacity
    after: ArchiveCapacity


def _fsync(path: Path) -> None:
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def _checked_region(
    source: BinaryIO, target: BinaryIO | None, length: int, digest: str, label: str
) -> None:
    remaining = length
    checksum = sha256()
    while remaining:
        chunk = source.read(min(remaining, _CHUNK_BYTES))
        if not chunk:
            raise ArchiveError(f"归档备份区间短于已发布长度：{label}")
        checksum.update(chunk)
        if target is not None:
            target.write(chunk)
        remaining -= len(chunk)
    if checksum.hexdigest() != digest:
        raise ArchiveError(f"归档备份校验失败：{label}")


def _published_agents(db: sqlite3.Connection) -> Iterator[tuple[str, int]]:
    yield from db.execute(
        """
        SELECT agent_id, COALESCE(MAX(published_end), 0)
        FROM agents LEFT JOIN action_archive_batches USING (agent_id) GROUP BY agent_id
        """
    )


def _backup_pack(
    db: sqlite3.Connection, source: AgentArchive, target: AgentArchive | None, end: int
) -> None:
    origin = source.directory / PACK_FILE
    copy = (target.directory / PACK_FILE).open("xb") if target else nullcontext()
    with copy as output, origin.open("rb") as stream:
        offset = 0
        for start, length, digest in db.execute(
            """
            SELECT byte_offset, byte_length, digest FROM action_archive_blocks
            WHERE agent_id=? ORDER BY byte_offset
            """,
            (source.agent_id,),
        ):
            if start != offset or start + length > end:
                raise ArchiveError(f"归档备份目录的追加区间无效：{source.agent_id}")
            _checked_region(stream, output, length, digest, f"{source.agent_id}@{offset}")
            offset += length
        if offset != end:
            raise ArchiveError(f"归档备份目录的发布末尾无效：{source.agent_id}")
        if output is None:
            if stream.read(1):
                raise ArchiveError(f"归档备份包含未发布尾部：{source.agent_id}")
        else:
            output.flush()
            os.fsync(output.fileno())


def _archive_root(database: Path) -> Path:
    return database.with_name(database.name + ".archive")


def _check_files(db: sqlite3.Connection, database: Path, snapshot: Path | None) -> None:
    indexes = ArchiveIndexes(db)
    origin = _archive_root(database)
    backup = _archive_root(snapshot) if snapshot else None
    for agent_id, end in _published_agents(db):
        live = indexes.ids(agent_id)
        if not end and not live:
            continue
        if not end or not live:
            raise ArchiveError(f"归档数据和索引目录不一致：{agent_id}")
        source = AgentArchive(origin, agent_id)
        target = AgentArchive(backup, agent_id) if backup else None
        if target:
            target.directory.mkdir(parents=True)
        _backup_pack(db, source, target, end)
        for index_id in live:
            copy = target.index_path(index_id).open("xb") if target else nullcontext()
            with copy as output, source.index_path(index_id).open("rb") as stream:
                _checked_region(
                    stream, output, os.fstat(stream.fileno()).st_size, index_id, index_id
                )
                if output is not None:
                    output.flush()
                    os.fsync(output.fileno())
        if target:
            sync_archive_directory(target.directory)
    if backup and backup.is_dir():
        sync_archive_directory(backup)


def _check_sqlite(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ArchiveError("备份 SQLite 完整性检查失败")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ArchiveError("备份 SQLite 外键检查失败")


def _backup(db: sqlite3.Connection, database: Path, destination: Path) -> Path:
    with tempfile.TemporaryDirectory(prefix=".ghrah-archive-", dir=destination.parent) as temp:
        # staging 在目标文件系统内，数据库和归档目录通过一次重命名发布。
        staging = Path(temp) / "snapshot"
        staging.mkdir()
        snapshot = staging / database.name
        with closing(sqlite3.connect(snapshot)) as target:
            db.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            with target:
                _check_files(target, database, snapshot)
                _check_sqlite(target)
        _fsync(snapshot)
        sync_archive_directory(staging)
        if destination.exists():
            raise FileExistsError(destination)
        staging.rename(destination)
        sync_archive_directory(destination.parent)
    return destination / database.name


def _checkpoint(db: sqlite3.Connection) -> None:
    busy, _, _ = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy:
        raise ArchiveError("SQLite checkpoint 被其他连接阻塞")


def _reclaim(db: sqlite3.Connection, database: Path) -> None:
    root = _archive_root(database)
    indexes = ArchiveIndexes(db)
    for agent_id, end in _published_agents(db):
        archive = AgentArchive(root, agent_id)
        if archive.directory.is_dir():
            with archive.writer() as writer:
                writer.recover(end, published_indexes=indexes.ids(agent_id))


@contextmanager
def _offline_database(database: Path) -> Iterator[tuple[Path, sqlite3.Connection]]:
    if not database.is_file():
        raise FileNotFoundError(database)
    with (
        lock_database(database) as locked,
        closing(
            sqlite3.connect(locked.as_uri() + "?mode=rw", uri=True, isolation_level=None)
        ) as db,
    ):
        owner = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if (owner, version) != (APPLICATION_ID, SCHEMA_VERSION):
            raise ArchiveError(f"请先用当前 Core 打开并升级数据库到 v{SCHEMA_VERSION}")
        yield locked, db


def _check_space(database: Path, destination: Path, usage: ArchiveCapacity) -> None:
    # SQLite VACUUM 在原库所在盘最多需要两份数据库的额外空间。
    sqlite_bytes = usage.sqlite_bytes + usage.wal_bytes
    working = sqlite_bytes * 2
    backup = sqlite_bytes + usage.published_data_bytes + usage.published_index_bytes
    if database.parent.stat().st_dev == destination.parent.stat().st_dev:
        working, backup = working + backup, 0
    if (
        shutil.disk_usage(database.parent).free < working
        or shutil.disk_usage(destination.parent).free < backup
    ):
        raise ArchiveError("磁盘可用空间不足，无法完成归档备份及 SQLite 压整")


def verify_archive_backup(database: Path) -> None:
    """恢复前复核 SQLite、已发布 Data Pack 前缀和有效索引。"""
    with _offline_database(database) as (locked, db):
        _check_sqlite(db)
        _check_files(db, locked, None)


def compact_archive_disk(database: Path, destination: Path) -> ArchiveDiskResult:
    """获取 Core 独占锁，备份已发布内容，再进行物理压整。"""
    destination = destination.absolute()
    if destination.exists():
        raise FileExistsError(destination)
    with _offline_database(database) as (locked, db):
        before = archive_capacity(db)
        _check_space(locked, destination, before)
        backup = _backup(db, locked, destination)
        _checkpoint(db)
        db.execute("VACUUM")
        _checkpoint(db)
        _reclaim(db, locked)
        return ArchiveDiskResult(backup, before, archive_capacity(db))
