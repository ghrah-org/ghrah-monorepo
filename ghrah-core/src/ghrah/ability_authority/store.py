"""Core 权威能力版本、候选和发布的 SQLite 不可变存储。"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghrah.ability_authority.models import (
    MAX_FILES,
    MAX_TREE_BYTES,
    new_id,
    now_iso,
)
from ghrah.legacy.errors import CoreError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS authority_trees (
    tree_id TEXT PRIMARY KEY,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS authority_files (
    tree_id TEXT NOT NULL REFERENCES authority_trees(tree_id),
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (tree_id, path)
);
CREATE TABLE IF NOT EXISTS authority_versions (
    version_id TEXT PRIMARY KEY,
    tree_id TEXT NOT NULL REFERENCES authority_trees(tree_id),
    digest TEXT NOT NULL,
    label TEXT NOT NULL,
    package_name TEXT,
    package_version TEXT,
    origin TEXT NOT NULL,
    baseline_version_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS authority_versions_created ON authority_versions(created_at);
CREATE TABLE IF NOT EXISTS authority_uploads (
    upload_id TEXT PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    payload_hash TEXT NOT NULL,
    baseline_version_id TEXT NOT NULL REFERENCES authority_versions(version_id),
    baseline_digest TEXT NOT NULL,
    origin_json TEXT NOT NULL,
    upload_format TEXT NOT NULL,
    max_chunk_bytes INTEGER NOT NULL,
    status TEXT NOT NULL,
    next_offset INTEGER NOT NULL,
    total_bytes INTEGER,
    archive_sha256 TEXT,
    candidate_id TEXT,
    created_at TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS authority_chunks (
    upload_id TEXT NOT NULL REFERENCES authority_uploads(upload_id),
    offset INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (upload_id, offset)
);
CREATE TABLE IF NOT EXISTS authority_candidates (
    candidate_id TEXT PRIMARY KEY,
    tree_id TEXT NOT NULL REFERENCES authority_trees(tree_id),
    digest TEXT NOT NULL,
    state TEXT NOT NULL,
    baseline_version_id TEXT NOT NULL REFERENCES authority_versions(version_id),
    baseline_digest TEXT NOT NULL,
    origin_json TEXT NOT NULL,
    changed_paths_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version_id TEXT
);
CREATE TABLE IF NOT EXISTS authority_promotions (
    promotion_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    candidate_id TEXT NOT NULL REFERENCES authority_candidates(candidate_id),
    expected_digest TEXT NOT NULL,
    status TEXT NOT NULL,
    version_id TEXT,
    version_label TEXT,
    created_at TEXT NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class StoredVersion:
    """权威存储中的一个不可变能力版本。"""

    version_id: str
    tree_id: str
    digest: str
    label: str
    package_name: str | None
    package_version: str | None
    origin: str
    baseline_version_id: str | None
    created_at: str


class AuthorityStore:
    """单个 Core 进程独占的权威能力存储连接。"""

    def __init__(self, database: str | Path) -> None:
        """打开数据库并初始化幂等表结构。"""
        self._database = str(database)
        self.connection = sqlite3.connect(self._database)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(_SCHEMA)

    def close(self) -> None:
        """关闭当前 Core 的存储连接。"""
        self.connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """以立即事务包裹跨表不变量。"""
        connection = self.connection
        if connection.in_transaction:
            connection.commit()
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        connection.commit()

    def insert_tree(
        self,
        connection: sqlite3.Connection,
        tree_id: str,
        digest: str,
        files: Mapping[str, bytes],
        created_at: str | None = None,
    ) -> None:
        """写入一个不可变的完整目录树。"""
        if len(files) > MAX_FILES:
            raise CoreError("ARCHIVE_TOO_LARGE", "文件数量超过上限")
        total = 0
        prepared: list[tuple[str, str, int, str, bytes]] = []
        for path, data in sorted(files.items()):
            if not isinstance(path, str) or not isinstance(data, bytes):
                raise CoreError("INVALID_ARCHIVE", "目录树只允许字节文件")
            total += len(data)
            if total > MAX_TREE_BYTES:
                raise CoreError("ARCHIVE_TOO_LARGE", "目录树超过大小上限")
            prepared.append(
                (tree_id, path, len(data), "sha256:" + hashlib.sha256(data).hexdigest(), data)
            )
        connection.execute(
            "INSERT INTO authority_trees(tree_id, digest, created_at) VALUES (?, ?, ?)",
            (tree_id, digest, created_at or now_iso()),
        )
        connection.executemany(
            "INSERT INTO authority_files(tree_id, path, size, sha256, data) VALUES (?, ?, ?, ?, ?)",
            prepared,
        )

    def _sync_row(self, row: Any) -> None:
        """把捕获成功的包版本复制为一条不可变权威版本。"""
        if row.problem is not None or not row.digest or not row.files:
            return
        material = f"{row.origin}:{row.full_name}:{row.version}:{row.digest}".encode()
        version_id = "ver_" + hashlib.sha256(material).hexdigest()[:24]
        if self.version(version_id) is not None:
            return
        try:
            files = {path: row.read(path) for path in row.files}
        except ValueError, OSError:
            return
        timestamp = now_iso()
        with self.transaction() as connection:
            self.insert_tree(connection, version_id, row.digest, files, timestamp)
            connection.execute(
                "INSERT INTO authority_versions(version_id, tree_id, digest, label, package_name, "
                "package_version, origin, baseline_version_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                (
                    version_id,
                    version_id,
                    row.digest,
                    f"{row.full_name}@{row.version}",
                    row.full_name,
                    row.version,
                    row.origin,
                    timestamp,
                ),
            )

    def sync_packages(self, rows: Iterable[Any]) -> None:
        """同步已发布的健康包版本；同一版本摘要重复调用保持幂等。"""
        for row in rows:
            self._sync_row(row)

    def _version(self, row: sqlite3.Row | None) -> StoredVersion | None:
        """把数据库行映射为只读版本记录。"""
        if row is None:
            return None
        return StoredVersion(
            version_id=row["version_id"],
            tree_id=row["tree_id"],
            digest=row["digest"],
            label=row["label"],
            package_name=row["package_name"],
            package_version=row["package_version"],
            origin=row["origin"],
            baseline_version_id=row["baseline_version_id"],
            created_at=row["created_at"],
        )

    def version(self, version_id: str) -> StoredVersion | None:
        """按标识读取不可变版本。"""
        row = self.connection.execute(
            "SELECT * FROM authority_versions WHERE version_id = ?", (version_id,)
        ).fetchone()
        return self._version(row)

    def versions(self) -> tuple[StoredVersion, ...]:
        """按创建时间和标识稳定列出全部版本。"""
        rows = self.connection.execute(
            "SELECT * FROM authority_versions ORDER BY created_at, version_id"
        ).fetchall()
        return tuple(version for row in rows if (version := self._version(row)) is not None)

    def tree_digest(self, tree_id: str) -> tuple[str, list[dict[str, Any]]]:
        """读取树的已存摘要和文件元数据，不返回文件正文。"""
        tree = self.connection.execute(
            "SELECT digest FROM authority_trees WHERE tree_id = ?", (tree_id,)
        ).fetchone()
        if tree is None:
            raise CoreError("NOT_FOUND", "不可变目录树不存在")
        rows = self.connection.execute(
            "SELECT path, size, sha256 FROM authority_files WHERE tree_id = ? ORDER BY path",
            (tree_id,),
        ).fetchall()
        return str(tree["digest"]), [dict(row) for row in rows]

    def tree_files(self, tree_id: str, paths: list[str]) -> dict[str, bytes]:
        """读取树的指定文件正文。"""
        if not paths:
            return {}
        placeholders = ",".join("?" for _ in paths)
        rows = self.connection.execute(
            f"SELECT path, size, sha256, data FROM authority_files "
            f"WHERE tree_id = ? AND path IN ({placeholders})",
            (tree_id, *paths),
        ).fetchall()
        result: dict[str, bytes] = {}
        for row in rows:
            data = bytes(row["data"])
            if (
                len(data) != row["size"]
                or "sha256:" + hashlib.sha256(data).hexdigest() != row["sha256"]
            ):
                raise CoreError("SNAPSHOT_UNAVAILABLE", "不可变目录树校验失败")
            result[str(row["path"])] = data
        return result

    def candidate_row(self, candidate_id: str) -> sqlite3.Row | None:
        """读取候选数据库行。"""
        return self.connection.execute(
            "SELECT * FROM authority_candidates WHERE candidate_id = ?", (candidate_id,)
        ).fetchone()

    def require_version(self, version_id: str) -> StoredVersion:
        """读取版本并在缺失时给出领域错误。"""
        version = self.version(version_id)
        if version is None:
            raise CoreError("NOT_FOUND", "能力版本不存在")
        return version

    def new_promotion_id(self) -> str:
        """分配发布结果标识。"""
        return new_id("prm")
