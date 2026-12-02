"""Core 各领域共用的数据库独占和事务。"""

import fcntl
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

APPLICATION_ID = 0x47485243


@contextmanager
def lock_database(database: Path) -> Iterator[Path]:
    """以解析后的数据库路径持有进程锁。"""
    database = database.resolve()
    database.parent.mkdir(parents=True, exist_ok=True)
    with database.with_suffix(database.suffix + ".lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
