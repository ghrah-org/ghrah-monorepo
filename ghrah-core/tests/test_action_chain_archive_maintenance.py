import asyncio
import sqlite3
import threading
from contextlib import closing

import pytest
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence import action_chain_archive_maintenance as maintenance
from ghrah.legacy.persistence.action_chain_archive_capacity import (
    HotNodeBytes,
    hot_node_bytes,
)
from ghrah.legacy.persistence.action_chain_archive_file import (
    PACK_FILE,
    AgentArchive,
)
from ghrah.legacy.persistence.action_chain_archive_maintenance import (
    ArchiveMaintenance,
    ArchivePolicy,
    archive_maintenance,
)
from ghrah.legacy.persistence.action_chain_archives import ActionArchives
from test_action_chain_archive import hot_history as hot_history

NOW = 1_700_002_000


def _hot_counts(db):
    return dict(db.execute("SELECT branch_id, COUNT(*) FROM action_chain_nodes GROUP BY branch_id"))


def _age_all(db):
    db.execute("UPDATE action_chain_nodes SET recorded_at='2023-11-14T22:13:20.000Z'")


def _unpacked(path):
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def test_idle_maintenance_seals_short_branch_and_keeps_paused_nodes(hot_history):
    data = hot_history
    with open_core(data.database) as core, closing(_unpacked(data.database)) as db:
        before = _hot_counts(db)
        assert core.archives.capacity().hot == hot_node_bytes(db)
        _age_all(db)
        worker = ArchiveMaintenance(
            ArchivePolicy(
                idle_seconds=120,
                keep_recent=512,
                batches_per_tick=1,
            )
        )
        first = worker.run(db, now=NOW)
        second = worker.run(db, now=NOW)
        assert (first.batches, second.batches) == (1, 1)
        assert first.archived_nodes and first.pending_nodes >= first.archived_nodes
        assert first.oldest_age_seconds == 2000
        assert not second.pressure
        assert _hot_counts(db)[data.nested] == before[data.nested]
        assert (
            db.execute("SELECT COUNT(DISTINCT agent_id) FROM action_archive_batches").fetchone()[0]
            == 2
        )
        capacity = core.archives.capacity()
        assert capacity.published_data_bytes > 0
        assert capacity.published_index_bytes > 0
        assert capacity.sqlite_bytes > 0 and capacity.archive_allocated_bytes > 0
        assert capacity.reclaimable_archive_bytes == 0 and capacity.missing_published_files == 0
        cold_agent = db.execute(
            "SELECT agent_id FROM action_archive_batches ORDER BY agent_id LIMIT 1"
        ).fetchone()[0]
        root = data.database.with_name(data.database.name + ".archive")
        pack = AgentArchive(root, cold_agent).directory / PACK_FILE
        with pack.open("ab") as stream:
            stream.write(b"unpublished")
        assert core.archives.capacity().reclaimable_archive_bytes == len(b"unpublished")


def test_window_seals_while_recent_and_preserves_requested_tail(hot_history):
    data = hot_history
    scope = (data.agent, data.main)
    with open_core(data.database) as core, closing(_unpacked(data.database)) as db:
        _age_all(db)
        recent = core.action_chains.history(*scope, limit=5)
        assert all(
            db.execute(
                "SELECT 1 FROM action_chain_nodes WHERE node_id=?", (node.node_id,)
            ).fetchone()
            for node in recent
        )
        worker = ArchiveMaintenance(
            ArchivePolicy(
                idle_seconds=4000,
                keep_recent=5,
                pressure_keep_recent=2,
                batches_per_tick=4,
            )
        )
        for _ in range(3):
            worker.run(db, now=NOW)
        assert (
            db.execute(
                "SELECT COUNT(*) FROM action_archive_blocks WHERE branch_id=?", (data.main,)
            ).fetchone()[0]
            > 0
        )
        assert all(
            db.execute(
                "SELECT 1 FROM action_chain_nodes WHERE node_id=?", (node.node_id,)
            ).fetchone()
            for node in recent
        )
        assert core.action_chains.history(*scope, limit=5) == recent


def test_pressure_continues_below_high_water_until_low_water(hot_history, monkeypatch):
    data = hot_history

    def measured(db):
        return HotNodeBytes(
            db.execute("SELECT count(*) FROM action_chain_nodes").fetchone()[0] * 100, False
        )

    monkeypatch.setattr(maintenance, "hot_node_bytes", measured)
    with open_core(data.database), closing(_unpacked(data.database)) as db:
        _age_all(db)
        initial = measured(db).bytes
        worker = ArchiveMaintenance(
            ArchivePolicy(
                idle_seconds=4000,
                keep_recent=512,
                pressure_keep_recent=2,
                high_water_bytes=initial - 1,
                low_water_bytes=initial // 2,
                batches_per_tick=1,
            )
        )
        first = worker.run(db, now=NOW)
        assert first.batches == 1
        assert first.after.bytes < worker.policy.high_water_bytes
        assert first.after.bytes > worker.policy.low_water_bytes
        assert first.pressure
        second = worker.run(db, now=NOW)
        assert second.batches == 1
        for _ in range(12):
            result = worker.run(db, now=NOW)
            if not result.pressure:
                break
        assert not result.pressure
        assert result.after.bytes <= worker.policy.low_water_bytes
        assert worker.run(db, now=NOW).batches == 0


def test_worker_isolates_capacity_limit_and_continues_other_agent(hot_history, monkeypatch):
    data = hot_history
    original = ActionArchives.seal_branch

    def seal(archives, agent, *args, **options):
        if agent == data.agent:
            raise CoreError("ARCHIVE_INDEX_LIMIT", "测试达到索引上限")
        return original(archives, agent, *args, **options)

    monkeypatch.setattr(ActionArchives, "seal_branch", seal)
    with open_core(data.database), closing(_unpacked(data.database)) as db:
        _age_all(db)
        result = ArchiveMaintenance(ArchivePolicy(idle_seconds=5)).run(db, now=NOW)
        assert result.batches == 1
        assert {issue.code for issue in result.issues} == {"ARCHIVE_INDEX_LIMIT"}
        assert {row[0] for row in db.execute("SELECT agent_id FROM action_archive_batches")} == {
            data.other
        }


@pytest.mark.parametrize(
    ("config", "policy"),
    [
        pytest.param(None, ArchivePolicy(), id="default"),
        pytest.param({"idle_seconds": 120}, ArchivePolicy(idle_seconds=120), id="custom"),
    ],
)
async def test_core_worker_defaults_on_and_waits_for_inflight_thread(
    hot_history, monkeypatch, config, policy
):
    data = hot_history
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    stopped = threading.Event()
    original = ArchiveMaintenance.run_database

    def run(worker, database):
        assert threading.current_thread() is not threading.main_thread()
        assert worker.policy == policy
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=5)
        try:
            return original(worker, database)
        finally:
            stopped.set()

    monkeypatch.setattr(ArchiveMaintenance, "run_database", run)
    with open_core(data.database), closing(_unpacked(data.database)) as db:
        _age_all(db)
        async with archive_maintenance(data.database, {"enabled": False}):
            await asyncio.sleep(0)
            assert not started.is_set()
        with pytest.raises(ValueError, match="未知字段"):
            async with archive_maintenance(data.database, {"enabled": True, "typo": 1}):
                pytest.fail("未知配置字段应在调度前报错")

        async def run_scope():
            async with archive_maintenance(data.database, config):
                await asyncio.wait_for(started.wait(), timeout=3)

        task = asyncio.create_task(run_scope())
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        async with asyncio.timeout(3):
            while not task.done():
                await asyncio.sleep(0.01)
        await task
        assert stopped.is_set()
        assert db.execute("SELECT COUNT(*) FROM action_archive_batches").fetchone()[0] > 0
