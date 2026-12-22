"""Core 各领域共用的数据库独占和事务。"""

import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from ghrah.legacy.persistence.file_lock import file_lock

APPLICATION_ID = 0x47485243


@contextmanager
def lock_database(database: Path) -> Iterator[Path]:
    """以解析后的数据库路径持有进程锁。"""
    database = database.resolve()
    database.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as resources:
        try:
            resources.enter_context(file_lock(database.with_suffix(database.suffix + ".lock")))
        except BlockingIOError as exc:
            raise ValueError("Core 数据根已有运行实例") from exc
        yield database


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """在事务内完成同一份领域事实的关联写入。"""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise


@contextmanager
def read_snapshot(db: sqlite3.Connection) -> Iterator[None]:
    """在需要多次读取目录和热表时固定同一个 SQL 快照。"""
    if db.in_transaction:
        yield
        return
    db.execute("BEGIN")
    try:
        yield
    finally:
        db.rollback()
