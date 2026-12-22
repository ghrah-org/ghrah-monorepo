"""Core 各领域共用的数据库独占和事务。"""

import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

from .file_lock import file_lock

# 触发器和显式写入共用事务身份。回滚后不会将其带到下一次提交。
_write_batch = ContextVar[str]("write_batch")


def write_batch() -> str:
    """返回当前写事务的批次标识，禁止在事务外记录执行事实。"""
    return _write_batch.get()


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
    token = _write_batch.set(uuid4().hex)
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        _write_batch.reset(token)


@contextmanager
def write_scope(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """组合多项领域写入时复用外层事务，单独调用时自行提交。"""
    if db.in_transaction:
        yield db
    else:
        with transaction(db):
            yield db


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
