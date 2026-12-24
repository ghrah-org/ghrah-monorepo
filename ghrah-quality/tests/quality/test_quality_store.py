# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""任务库：持久化、状态读写、列表分页、崩溃恢复认领。"""

from __future__ import annotations

import json

import pytest
from ghrah.subject.quality.errors import QualityNotFoundError, QualityUnavailableError
from ghrah.subject.quality.models import (
    CheckState,
    CheckStatus,
    EngineInfo,
    ErrorInfo,
    Progress,
    utc_now,
)
from ghrah.subject.quality.report import build_report
from ghrah.subject.quality.store import (
    DB_FILE,
    REPORT_EXPORT,
    TRAJECTORY_FILE,
    CheckStore,
    host_name,
)
from ghrah.subject.quality.task import build_task

from .domain_helpers import all_pass_items, make_package

_STALE = "2020-01-01T00:00:00Z"


def _task(
    tmp_path,
    *,
    check_id: str,
    created_at: str = "2026-01-01T00:00:00Z",
    project_id: str | None = None,
):
    package = make_package(tmp_path / "pkg")
    task, facts = build_task(
        package=package,
        check_id=check_id,
        created_at=created_at,
        project_id=project_id,
    )
    return task, facts


def _running(
    check_id: str,
    *,
    heartbeat: str,
    owner_pid: int = 999_999,
    attempts: int = 0,
    owner_host: str | None = None,
):
    return CheckStatus(
        check_id=check_id,
        state=CheckState.RUNNING,
        created_at="2026-01-01T00:00:00Z",
        started_at=heartbeat,
        heartbeat_at=heartbeat,
        owner_pid=owner_pid,
        owner_host=owner_host,
        attempts=attempts,
        progress=Progress(items_total=6),
    )


def test_create_persists_task_and_facts(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="a" * 32)
        export_dir = store.create(task, facts)

        assert store.db_path.is_file()
        assert store.exists(task.check_id)
        status = store.read_status(task.check_id)
        assert status.state is CheckState.QUEUED
        assert store.read_task(task.check_id).target_skill == "demo-guide"
        restored = store.read_facts(task.check_id)
        # 正文随 facts 一起持久化：崩溃恢复要用同一份快照重跑。
        assert restored.body_text.startswith("---")
        assert store.read_report(task.check_id) is None
        assert export_dir.name == task.check_id
    finally:
        store.close()


def test_rows_survive_a_new_store_instance(tmp_path):
    first = CheckStore(tmp_path / "checks")
    task, facts = _task(tmp_path, check_id="b" * 32)
    first.create(task, facts)
    first.close()

    second = CheckStore(tmp_path / "checks")
    try:
        assert second.read_status(task.check_id).state is CheckState.QUEUED
    finally:
        second.close()


def test_duplicate_check_id_is_rejected(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="c" * 32)
        store.create(task, facts)
        with pytest.raises(QualityUnavailableError, match="已存在"):
            store.create(task, facts)
    finally:
        store.close()


def test_status_roundtrip(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="d" * 32)
        store.create(task, facts)
        status = CheckStatus(
            check_id=task.check_id,
            state=CheckState.RUNNING,
            created_at=task.created_at,
            started_at=utc_now(),
            heartbeat_at=utc_now(),
            owner_pid=1234,
            attempts=1,
            progress=Progress(items_total=6, items_done=2, current="grep"),
            error=ErrorInfo(code="x", detail="y"),
        )
        store.write_status(status)

        restored = store.read_status(task.check_id)
        assert restored.state is CheckState.RUNNING
        assert restored.progress.current == "grep"
        assert restored.attempts == 1
        assert restored.error is not None and restored.error.code == "x"
    finally:
        store.close()


def test_report_is_written_to_db_and_exported(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="e" * 32)
        store.create(task, facts)
        report = build_report(
            task=task,
            items=all_pass_items(),
            engine=EngineInfo(kind="fake", model="fake"),
        )
        export = store.write_report(report)

        assert export.name == REPORT_EXPORT
        assert export.is_file()
        restored = store.read_report(task.check_id)
        assert restored is not None
        assert restored.verdict == report.verdict
        assert restored.static.skill.counts.passed == 6
    finally:
        store.close()


def test_illegal_and_unknown_check_ids_are_not_found(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        for bad in ("../etc", "ABCDEF12", "", "a", "a/b"):
            with pytest.raises(QualityNotFoundError):
                store.read_status(bad)
        with pytest.raises(QualityNotFoundError):
            store.read_status("f" * 32)
    finally:
        store.close()


def test_list_orders_by_created_at_desc_and_pages(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        for index in range(3):
            task, facts = _task(
                tmp_path,
                check_id=f"{index:032x}",
                created_at=f"2026-01-0{index + 1}T00:00:00Z",
            )
            store.create(task, facts)

        first = store.list_summaries(limit=2)
        assert [item.check_id for item in first.items] == [f"{2:032x}", f"{1:032x}"]
        assert first.has_more is True
        assert first.next_cursor

        second = store.list_summaries(limit=2, cursor=first.next_cursor)
        assert [item.check_id for item in second.items] == [f"{0:032x}"]
        assert second.has_more is False
    finally:
        store.close()


def test_empty_root_lists_nothing(tmp_path):
    store = CheckStore(tmp_path / "missing")
    try:
        page = store.list_summaries()
        assert page.items == []
        assert page.has_more is False
    finally:
        store.close()


def test_trajectory_is_appended_as_jsonl(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="1" * 32)
        export_dir = store.create(task, facts)
        store.append_trajectory(task.check_id, {"turn": 1})
        store.append_trajectory(task.check_id, {"turn": 2})

        lines = (export_dir / TRAJECTORY_FILE).read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["turn"] for line in lines] == [1, 2]
    finally:
        store.close()


def test_trajectory_stops_at_limit(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="2" * 32)
        export_dir = store.create(task, facts)
        store.append_trajectory(task.check_id, {"turn": 1}, limit_bytes=10)
        size = (export_dir / TRAJECTORY_FILE).stat().st_size
        store.append_trajectory(task.check_id, {"turn": 2}, limit_bytes=size)

        assert len((export_dir / TRAJECTORY_FILE).read_text(encoding="utf-8").splitlines()) == 1
    finally:
        store.close()


def test_stale_running_task_is_requeued(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="3" * 32)
        store.create(task, facts)
        store.write_status(_running(task.check_id, heartbeat=_STALE))

        recovered = store.requeue_orphans(stale_after_s=1800, is_live=lambda _: False)
        assert [item.task.check_id for item in recovered] == [task.check_id]
        assert recovered[0].attempts == 1
        assert recovered[0].facts.body_text.startswith("---")

        row = store.read_status(task.check_id)
        assert row.state is CheckState.QUEUED
        assert row.attempts == 1
        assert row.owner_pid is None
        assert row.heartbeat_at is None
    finally:
        store.close()


def test_fresh_heartbeat_is_not_stolen(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="4" * 32)
        store.create(task, facts)
        store.write_status(_running(task.check_id, heartbeat=utc_now()))

        recovered = store.requeue_orphans(stale_after_s=1800, is_live=lambda _: False)
        assert recovered == []
        assert store.read_status(task.check_id).state is CheckState.RUNNING
    finally:
        store.close()


def test_live_task_is_not_stolen_even_if_heartbeat_is_old(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="5" * 32)
        store.create(task, facts)
        store.write_status(_running(task.check_id, heartbeat=_STALE))

        recovered = store.requeue_orphans(
            stale_after_s=1800,
            is_live=lambda check_id: check_id == task.check_id,
        )
        assert recovered == []
    finally:
        store.close()


def test_same_host_dead_pid_is_recovered_with_fresh_heartbeat(tmp_path):
    """同机持有者进程已死时立刻回收，不必等租约过期（崩溃恢复的主要路径）。"""

    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="9" * 32)
        store.create(task, facts)
        store.write_status(_running(task.check_id, heartbeat=utc_now(), owner_host=host_name()))

        recovered = store.requeue_orphans(stale_after_s=1800, is_live=lambda _: False)
        assert [item.task.check_id for item in recovered] == [task.check_id]
        assert recovered[0].attempts == 1
    finally:
        store.close()


def test_live_pid_on_same_host_is_not_stolen(tmp_path):
    """同机 pid 还活着（哪怕不是本进程）就不能抢，交给租约兜底。"""

    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="a" * 32)
        store.create(task, facts)
        import os

        store.write_status(
            _running(
                task.check_id,
                heartbeat=utc_now(),
                owner_pid=os.getpid(),
                owner_host=host_name(),
            )
        )

        recovered = store.requeue_orphans(stale_after_s=1800, is_live=lambda _: False)
        assert recovered == []
    finally:
        store.close()


def test_recovery_gives_up_after_max_attempts(tmp_path):
    store = CheckStore(tmp_path / "checks", max_attempts=1)
    try:
        task, facts = _task(tmp_path, check_id="6" * 32)
        store.create(task, facts)
        store.write_status(_running(task.check_id, heartbeat=_STALE, attempts=1))

        recovered = store.requeue_orphans(stale_after_s=1800, is_live=lambda _: False)
        assert recovered == []
        row = store.read_status(task.check_id)
        assert row.state is CheckState.FAILED
        assert row.error is not None
        assert row.error.code == "recovered_attempts_exceeded"
    finally:
        store.close()


def test_mark_failed_only_touches_unfinished_rows(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="7" * 32)
        store.create(task, facts)
        store.write_status(
            CheckStatus(check_id=task.check_id, state=CheckState.DONE, created_at=task.created_at)
        )
        store.mark_failed(task.check_id, "recovery_failed", "no engine")
        assert store.read_status(task.check_id).state is CheckState.DONE
    finally:
        store.close()


def test_db_file_is_created_under_root(tmp_path):
    store = CheckStore(tmp_path / "checks")
    try:
        task, facts = _task(tmp_path, check_id="8" * 32)
        store.create(task, facts)
        assert (tmp_path / "checks" / DB_FILE).is_file()
    finally:
        store.close()


def test_v1_database_is_migrated_in_place(tmp_path):
    """旧库（无 owner_host 列）打开时自动加列，已有任务行照常可读。"""

    import sqlite3

    root = tmp_path / "checks"
    root.mkdir(parents=True)
    legacy = sqlite3.connect(root / DB_FILE)
    try:
        legacy.executescript(
            """
            CREATE TABLE quality_checks (
                check_id TEXT PRIMARY KEY, state TEXT NOT NULL,
                package TEXT NOT NULL DEFAULT '', ability TEXT NOT NULL DEFAULT '',
                target_skill TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
                started_at TEXT, finished_at TEXT, heartbeat_at TEXT,
                owner_pid INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
                progress_json TEXT NOT NULL DEFAULT '{}',
                engine_json TEXT NOT NULL DEFAULT '{}', error_json TEXT,
                task_json TEXT NOT NULL, facts_json TEXT, report_json TEXT
            );
            PRAGMA user_version=1;
            """
        )
        legacy.commit()
    finally:
        legacy.close()

    store = CheckStore(root)
    try:
        task, facts = _task(tmp_path, check_id="b" * 32)
        store.create(task, facts)
        restored = store.read_status(task.check_id)
        assert restored.state is CheckState.QUEUED
        assert restored.owner_host == host_name()
    finally:
        store.close()


def test_project_id_is_persisted_and_scopes_the_list(tmp_path) -> None:
    """``project_id`` 落库；``list_summaries(project_id=...)`` 只回该 Project。"""

    store = CheckStore(tmp_path / "checks")
    try:
        for check_id, project in (("a" * 8, "proj-a"), ("b" * 8, "proj-b"), ("c" * 8, None)):
            task, facts = _task(tmp_path, check_id=check_id, project_id=project)
            store.create(task, facts)

        everything = store.list_summaries()
        assert [item.check_id for item in everything.items] == ["a" * 8, "b" * 8, "c" * 8]

        only_a = store.list_summaries(project_id="proj-a")
        assert [item.check_id for item in only_a.items] == ["a" * 8]
        assert only_a.items[0].project_id == "proj-a"

        only_c = store.list_summaries(project_id="missing")
        assert only_c.items == []
        assert only_c.has_more is False
    finally:
        store.close()


def test_schema_v2_database_gains_project_id(tmp_path) -> None:
    """旧库（schema v2，无 ``project_id`` 列）打开时自动补列，老任务按 None 处理。"""

    import sqlite3

    root = tmp_path / "checks"
    root.mkdir()
    connection = sqlite3.connect(root / DB_FILE)
    connection.executescript(
        """
        CREATE TABLE quality_checks (
            check_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            package TEXT NOT NULL DEFAULT '',
            ability TEXT NOT NULL DEFAULT '',
            target_skill TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            heartbeat_at TEXT,
            owner_pid INTEGER,
            owner_host TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            progress_json TEXT NOT NULL DEFAULT '{}',
            engine_json TEXT NOT NULL DEFAULT '{}',
            error_json TEXT,
            task_json TEXT NOT NULL,
            facts_json TEXT,
            report_json TEXT
        );
        PRAGMA user_version=2;
        """
    )
    connection.execute(
        "INSERT INTO quality_checks (check_id, state, created_at, task_json)"
        " VALUES (?, 'done', '2026-01-01T00:00:00Z', '{}')",
        ("d" * 8,),
    )
    connection.commit()
    connection.close()

    store = CheckStore(root)
    try:
        page = store.list_summaries()
        assert [item.check_id for item in page.items] == ["d" * 8]
        assert page.items[0].project_id is None
    finally:
        store.close()
