"""低优先级 ActionChain 后台归档维护。"""

import asyncio
import logging
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass, fields
from pathlib import Path
from time import time
from uuid import uuid4

from ghrah.errors import CoreError

from .action_chain_archive_capacity import HotNodeBytes, hot_node_bytes
from .action_chain_archive_wire import ArchiveError
from .action_chain_archives import ARCHIVABLE_NODE, ActionArchives

_logger = logging.getLogger(__name__)
_CANDIDATES = f"""
SELECT s.agent_id, n.session_id, n.branch_id, COUNT(*) AS hot_nodes,
    SUM(CASE WHEN {ARCHIVABLE_NODE} THEN 1 ELSE 0 END) AS movable,
    unixepoch(MAX(n.recorded_at)) AS last_activity,
    unixepoch(MIN(CASE WHEN {ARCHIVABLE_NODE} THEN n.recorded_at END)) AS oldest
FROM action_chain_nodes n JOIN sessions s USING (session_id)
JOIN action_chain_branches b USING (session_id, branch_id)
WHERE b.head_node_id IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.branch_id = n.branch_id
                     AND d.state IN ('pending', 'processing', 'paused', 'resume_queued'))
    AND NOT EXISTS (SELECT 1 FROM branch_compaction_requests p WHERE p.branch_id = n.branch_id
                     AND p.state IN ('queued', 'running'))
    AND NOT EXISTS (SELECT 1 FROM context_requests c
                     WHERE c.agent_id = s.agent_id AND c.state = 'running')
GROUP BY n.branch_id
HAVING movable > 0
ORDER BY oldest, n.branch_id
"""


@dataclass(frozen=True, slots=True)
class ArchivePolicy:
    """窗口、空闲、热预算和每轮维护工作量。"""

    interval_seconds: int = 60
    idle_seconds: int = 900
    keep_recent: int = 512
    pressure_keep_recent: int = 8
    high_water_bytes: int = 64 * 1024 * 1024
    low_water_bytes: int = 32 * 1024 * 1024
    batches_per_tick: int = 4
    scan_per_tick: int = 32

    def __post_init__(self) -> None:
        if any(type(getattr(self, field.name)) is not int for field in fields(self)) or not (
            1 <= self.interval_seconds <= 86400
            and 1 <= self.idle_seconds <= 2**31 - 1
            and 0 <= self.pressure_keep_recent <= self.keep_recent <= 65536
            and 0 <= self.low_water_bytes < self.high_water_bytes <= 2**63 - 1
            and 1 <= self.batches_per_tick <= self.scan_per_tick <= 128
        ):
            raise ValueError("ActionChain 归档维护参数无效")


@dataclass(frozen=True, slots=True)
class ArchiveIssue:
    """一次候选被跳过的结构化原因。"""

    agent_id: str
    branch_id: str
    code: str


@dataclass(frozen=True, slots=True)
class ArchivePass:
    """维护开始时的候选积压和完成后的热预算。"""

    before: HotNodeBytes
    after: HotNodeBytes
    pressure: bool
    pending_nodes: int
    oldest_age_seconds: int | None
    batches: int
    archived_nodes: int
    index_merges: int
    issues: tuple[ArchiveIssue, ...]


class ArchiveMaintenance:
    """在 Core 数据所有者进程内按轮转调度显式封存。"""

    def __init__(self, policy: ArchivePolicy) -> None:
        self.policy = policy
        self._pressure = False
        self._cursor = ""
        self._index_cursor = ""

    def _update_pressure(self, hot: HotNodeBytes) -> None:
        if self._pressure:
            self._pressure = hot.bytes > self.policy.low_water_bytes
        else:
            self._pressure = hot.bytes >= self.policy.high_water_bytes

    def _keep(self, row: sqlite3.Row, now: int) -> int:
        stamp = row["last_activity"]
        if stamp is not None and now - stamp >= self.policy.idle_seconds:
            return 0
        return self.policy.pressure_keep_recent if self._pressure else self.policy.keep_recent

    def run(self, db: sqlite3.Connection, *, now: int | None = None) -> ArchivePass:
        """执行一次有界维护，锁争用或局部损坏留给下一轮重试。"""
        now = int(time()) if now is None else now
        before = after = hot_node_bytes(db)
        self._update_pressure(before)
        candidates = defaultdict(list)
        pending, oldest = 0, None
        for row in db.execute(_CANDIDATES):
            keep = self._keep(row, now)
            count = min(row["movable"], row["hot_nodes"] - keep)
            if count <= 0:
                continue
            candidates[row["agent_id"]].append(row)
            pending += count
            stamp = row["oldest"]
            if stamp is not None and (oldest is None or stamp < oldest):
                oldest = stamp

        archive = ActionArchives(db)
        ordered = sorted(candidates)
        start = bisect_right(ordered, self._cursor)
        scanned, batches, nodes = 0, 0, 0
        issues = []
        for agent_id in ordered[start:] + ordered[:start]:
            if batches >= self.policy.batches_per_tick or scanned >= self.policy.scan_per_tick:
                break
            self._cursor = agent_id
            for row in candidates[agent_id]:
                if scanned >= self.policy.scan_per_tick:
                    break
                keep = self._keep(row, now)
                if row["hot_nodes"] <= keep:
                    continue
                scanned += 1
                branch = row["branch_id"]
                try:
                    receipt = archive.seal_branch(
                        agent_id,
                        row["session_id"],
                        branch,
                        f"maint-{uuid4().hex}",
                        keep_recent=keep,
                    )
                except CoreError as exc:
                    issues.append(ArchiveIssue(agent_id, branch, exc.code))
                    if exc.code == "ARCHIVE_INDEX_LIMIT":
                        break
                    continue
                except ArchiveError, OSError, sqlite3.OperationalError:
                    issues.append(ArchiveIssue(agent_id, branch, "ARCHIVE_IO"))
                    _logger.exception(
                        "ActionChain 归档候选失败 agent=%s branch=%s", agent_id, branch
                    )
                    break
                if receipt is None:
                    issues.append(ArchiveIssue(agent_id, branch, "ARCHIVE_NO_WORK"))
                    continue
                batches += 1
                nodes += sum(block.info.count for block in receipt.blocks)
                after = hot_node_bytes(db)
                self._update_pressure(after)
                break

        merges = 0
        for agent_id in archive.indexes.candidates(self._index_cursor, self.policy.scan_per_tick):
            self._index_cursor = agent_id
            try:
                merges += archive.compact_indexes(agent_id)
            except ArchiveError, OSError, sqlite3.OperationalError:
                issues.append(ArchiveIssue(agent_id, "", "ARCHIVE_INDEX_IO"))
                _logger.exception("ActionChain 索引整并失败 agent=%s", agent_id)
            if merges >= self.policy.batches_per_tick:
                break

        return ArchivePass(
            before,
            after,
            self._pressure,
            pending,
            max(0, now - oldest) if oldest is not None else None,
            batches,
            nodes,
            merges,
            tuple(issues),
        )

    def run_database(self, database: Path) -> ArchivePass:
        """在维护线程自己的 SQLite 连接执行一轮。调用者持有 Core 进程锁。"""
        with closing(
            sqlite3.connect(
                database.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=0.25
            )
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = FULL")
            return self.run(db)


def _enabled_policy(config: object) -> ArchivePolicy | None:
    if config is None:
        return ArchivePolicy()
    if not isinstance(config, dict):
        raise ValueError("action_chain_archive 必须是配置表")
    options = dict(config)
    enabled = options.pop("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("action_chain_archive.enabled 必须是布尔值")
    try:
        policy = ArchivePolicy(**options)
    except TypeError as exc:
        raise ValueError("ActionChain 归档配置包含未知字段") from exc
    return policy if enabled else None


@asynccontextmanager
async def archive_maintenance(database: Path, config: object) -> AsyncIterator[None]:
    """默认随 Core 运行后台维护，并在释放数据锁前等当前批次结束。"""
    policy = _enabled_policy(config)
    if policy is None:
        yield
        return
    service = ArchiveMaintenance(policy)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()

    async def maintain(executor: ThreadPoolExecutor) -> None:
        while not stop.is_set():
            try:
                result = await loop.run_in_executor(executor, service.run_database, database)
                if (
                    result.batches
                    or result.pending_nodes
                    or result.issues
                    or result.pressure
                    or result.index_merges
                ):
                    _logger.info(
                        "ActionChain 归档 hot=%d estimated=%s pressure=%s pending=%d oldest=%s "
                        "batches=%d nodes=%d index_merges=%d issues=%s",
                        result.after.bytes,
                        result.after.estimated,
                        result.pressure,
                        result.pending_nodes,
                        result.oldest_age_seconds,
                        result.batches,
                        result.archived_nodes,
                        result.index_merges,
                        [issue.code for issue in result.issues],
                    )
            except sqlite3.Error, OSError:
                _logger.exception("ActionChain 后台归档暂不可用")
            try:
                await asyncio.wait_for(stop.wait(), timeout=policy.interval_seconds)
            except TimeoutError:
                pass

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="action-chain-archive") as executor:
        task = asyncio.create_task(maintain(executor), name="action-chain-archive-maintenance")
        try:
            yield
        finally:
            stop.set()
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
