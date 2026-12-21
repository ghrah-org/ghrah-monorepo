import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from ghrah.legacy.core import open_core
from ghrah.legacy.persistence.action_chain_archive_disk import (
    compact_archive_disk,
    verify_archive_backup,
)
from ghrah.legacy.persistence.action_chain_archive_file import (
    PACK_FILE,
    AgentArchive,
)
from ghrah.legacy.persistence.action_chain_archive_maintenance import (
    ArchiveMaintenance,
    ArchivePolicy,
)
from ghrah.legacy.persistence.action_chain_archive_wire import ArchiveError
from ghrah.legacy.persistence.action_chain_archives import ActionArchives
from test_action_chain_archive import hot_history as hot_history


def _seal(core, data):
    main = (data.agent, data.main)
    peer = (data.agent, data.side)
    requests = [
        (main, "first", 10),
        (main, "second", 6),
        (main, "third", 0),
        (peer, "other-branch", 0),
    ]
    receipts = [
        core.archives.seal_branch(*scope, request, keep_recent=keep)
        for scope, request, keep in requests
    ]
    assert all(receipts)
    return main, peer, requests, receipts


def _files(data):
    return AgentArchive(data.database.with_name(data.database.name + ".archive"), data.agent)


def _check_history(core, data, requests, receipts):
    for (scope, request, keep), receipt in zip(requests, receipts, strict=True):
        assert core.archives.seal_branch(*scope, request, keep_recent=keep) == receipt
    for scope, (_, path) in data.paths.items():
        assert core.action_chains.history(*scope, limit=100) == path


def test_index_merge_preserves_snapshots_receipts_and_branches(hot_history):
    data = hot_history
    with open_core(data.database) as core, closing(sqlite3.connect(data.database)) as old:
        main, peer, requests, receipts = _seal(core, data)
        main_head, peer_head = (data.paths[scope][1][0] for scope in (main, peer))
        old.row_factory = sqlite3.Row
        old.execute("BEGIN")
        old_catalog = ActionArchives(old)
        old_ids = set(old_catalog.indexes.ids(data.agent))
        assert len(old_ids) == 4
        assert old_catalog.node(data.agent, main_head.node_id) == main_head
        assert core.archives.compact_indexes(data.agent)
        assert not core.archives.compact_indexes(data.agent)
        new_ids = set(core.archives.indexes.ids(data.agent))
        assert len(new_ids) == 1 and not new_ids & old_ids
        assert old_catalog.node(data.agent, main_head.node_id) == main_head
        assert old_catalog.node(data.agent, peer_head.node_id) == peer_head
        assert core.archives.node(data.agent, peer_head.node_id) == peer_head
        assert core.archives.node(data.other, main_head.node_id) is None
        assert core.archives.capacity().reclaimable_archive_bytes > 0
        _check_history(core, data, requests, receipts)
        assert {p.stem for p in _files(data).directory.glob("*.idx")} == new_ids | old_ids
    with open_core(data.database) as core:
        assert set(core.archives.indexes.ids(data.agent)) == new_ids
        assert {p.stem for p in _files(data).directory.glob("*.idx")} == new_ids
        _check_history(core, data, requests, receipts)


def test_failed_index_publication(hot_history, monkeypatch):
    data = hot_history
    with open_core(data.database) as core:
        _, _, requests, receipts = _seal(core, data)
    with (
        open_core(data.database) as core,
        closing(sqlite3.connect(data.database, isolation_level=None)) as writer,
    ):
        writer.row_factory = sqlite3.Row
        old_ids = set(core.archives.indexes.ids(data.agent))
        assert old_ids == {receipt.index_id for receipt in receipts}
        with monkeypatch.context() as patch:

            def fail_add(*_args):
                raise OSError("索引已写盘但未提交")

            patch.setattr(core.archives.indexes, "add", fail_add)
            with pytest.raises(OSError, match="未提交"):
                core.archives.compact_indexes(data.agent)
        assert set(core.archives.indexes.ids(data.agent)) == old_ids
        assert len(list(_files(data).directory.glob("*.idx"))) == 5
        _check_history(core, data, requests, receipts)
        result = ArchiveMaintenance(ArchivePolicy(keep_recent=1000)).run(writer, now=0)
        assert result.batches == 0 and result.index_merges == 1
        _check_history(core, data, requests, receipts)
    with open_core(data.database) as core:
        assert len(list(_files(data).directory.glob("*.idx"))) == 1
        _check_history(core, data, requests, receipts)


def test_offline_vacuum_verified_backup_and_recovery(hot_history):
    data = hot_history
    # Windows 默认路径长度下，pytest 的长临时路径叠加备份归档的 SHA-256 目录会超过 MAX_PATH。
    with TemporaryDirectory(prefix="ghrah-b-") as short:
        destination = Path(short) / "b"
        with open_core(data.database) as core:
            _, _, requests, receipts = _seal(core, data)
            assert core.archives.compact_indexes(data.agent)
            with pytest.raises(ValueError, match="已有运行实例"):
                compact_archive_disk(data.database, destination)
        with closing(sqlite3.connect(data.database)) as db, db:
            db.execute("CREATE TABLE exercise_space(value BLOB)")
            db.execute("INSERT INTO exercise_space VALUES (zeroblob(2097152))")
            db.execute("DROP TABLE exercise_space")
        assert not destination.exists()
        pack = _files(data).directory / PACK_FILE
        original = pack.read_bytes()
        pack.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        with pytest.raises(ArchiveError, match="校验失败"):
            compact_archive_disk(data.database, destination)
        assert not destination.exists()
        assert len(list(_files(data).directory.glob("*.idx"))) == 5
        pack.write_bytes(original + b"unpublished tail")
        result = compact_archive_disk(data.database, destination)
        assert result.before.sqlite_free_bytes >= 2 * 1024 * 1024
        assert result.after.sqlite_free_bytes == result.after.wal_bytes == 0
        assert result.after.sqlite_bytes < result.before.sqlite_bytes
        assert result.before.reclaimable_archive_bytes > 0
        assert result.after.reclaimable_archive_bytes == result.after.missing_published_files == 0
        assert (
            result.before.published_data_bytes == result.after.published_data_bytes == len(original)
        )
        assert pack.read_bytes() == original
        assert result.backup_database == destination / data.database.name
        backup_root = destination / (data.database.name + ".archive")
        backup = AgentArchive(backup_root, data.agent)
        assert (backup.directory / PACK_FILE).read_bytes() == original
        assert len(list(backup.directory.glob("*.idx"))) == 1
        with pytest.raises(FileExistsError):
            compact_archive_disk(data.database, destination)
        verify_archive_backup(result.backup_database)
        backup_pack = backup.directory / PACK_FILE
        backup_pack.write_bytes(original + b"invalid backup tail")
        with pytest.raises(ArchiveError, match="未发布尾部"):
            verify_archive_backup(result.backup_database)
        backup_pack.write_bytes(original)
        for database in (data.database, result.backup_database):
            with open_core(database) as core:
                _check_history(core, data, requests, receipts)
