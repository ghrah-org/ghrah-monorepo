"""在真实主库验证事务回滚、修订竞争与引用关系投影。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from ghrah_subject.adapters.persistence.creation_store import SQLiteCreationStore
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.entity.creation import CoreReceipt
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from template_fixture import TemplateFixture

CONFIG = {"metadata": {"namespace": "demo", "name": "writer"}}


@pytest.mark.parametrize("fault", ["receipt", "revision", "archive"])
def test_injected_failure_rolls_back_complete_change(tmp_path, fault):
    with open_database(tmp_path / "subject.db") as db:
        store = TemplateFixture(db)

        def create():
            return store.create("owner", request_id="create", config=CONFIG)

        if fault == "receipt":
            event = "BEFORE INSERT ON requests"
            operation = create
        else:
            ref = create().value["template_id"]

            def update():
                return store.update(template_id=ref, expected_revision=1, config={"title": "new"})

            if fault == "revision":
                event = (
                    "BEFORE INSERT ON agent_templates WHEN NEW.revision = 2 AND NOT EXISTS "
                    "(SELECT 1 FROM agent_templates WHERE is_latest = 1)"
                )
                operation = update
            else:
                update()
                event = "AFTER UPDATE OF archived_at ON agent_templates WHEN NEW.revision=2"

                def operation():
                    return store.archive(template_id=ref, expected_revision=2)

        def state():
            return [
                db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("agent_templates", "requests")
            ]

        before = state()
        db.execute(
            f"CREATE TEMP TRIGGER fail_write {event} "
            "BEGIN SELECT RAISE(ABORT,'simulated failure'); END"
        )
        with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
            operation()
        assert not db.in_transaction and state() == before
        db.execute("DROP TRIGGER fail_write")
        assert operation().changed
        assert db.execute("SELECT sum(is_latest) FROM agent_templates").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM requests").fetchone()[0] == 1


@pytest.mark.parametrize("request_ids", [("same", "same"), ("one", "two")])
def test_concurrent_creators_share_receipt_or_reject_occupied_identity(tmp_path, request_ids):
    path = tmp_path / "subject.db"
    with open_database(path) as db:
        barrier = Barrier(2, timeout=5)

        def create(request_id):
            with closing(sqlite3.connect(path, isolation_level=None, timeout=5)) as connection:
                connection.row_factory = sqlite3.Row
                store = TemplateFixture(connection)
                barrier.wait()
                try:
                    return store.create("owner", request_id=request_id, config=CONFIG)
                except SubjectError as error:
                    assert error.code == "CONFLICT"
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, request_ids))
        assert sum(result is not None and result.changed for result in results) == 1
        if request_ids[0] == request_ids[1]:
            assert results[0].value == results[1].value
        else:
            assert results.count(None) == 1
        assert db.execute("SELECT count(*) FROM requests").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM agent_templates").fetchone()[0] == 1


def test_historical_identity_alone_prevents_reuse(tmp_path):
    with open_database(tmp_path / "subject.db") as db:
        store = TemplateFixture(db)
        store.create("owner", request_id="first", config=CONFIG)
        # 模拟只有历史记录的旧库，身份仍不能重新分配。
        db.execute("UPDATE agent_templates SET is_latest=0")
        before = db.total_changes
        with pytest.raises(SubjectError) as exc:
            store.create("owner", request_id="another", config=CONFIG)
        assert exc.value.code == "CONFLICT"
        assert db.total_changes == before


@pytest.mark.parametrize("other", ["update", "archive"])
def test_concurrent_writers_observe_one_committed_revision(tmp_path, other):
    path = tmp_path / "subject.db"
    with open_database(path) as db:
        ref = (
            TemplateFixture(db)
            .create("owner", request_id="first", config=CONFIG)
            .value["template_id"]
        )
        gate = Barrier(2, timeout=5)

        def submit(action):
            # 两个独立连接竞争同一写锁，服务实例仍持有原目录锁。
            with closing(sqlite3.connect(path, isolation_level=None, timeout=5)) as second:
                second.row_factory = sqlite3.Row
                store = TemplateFixture(second)
                gate.wait()
                try:
                    if action == "update":
                        store.update(
                            template_id=ref, expected_revision=1, config={"title": "winner"}
                        )
                    else:
                        store.archive(template_id=ref, expected_revision=1)
                    return action
                except SubjectError as exc:
                    return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = set(pool.map(submit, ["update", other]))
        rows = db.execute(
            "SELECT revision,is_latest,archived_at FROM agent_templates ORDER BY revision"
        ).fetchall()
        if "update" in outcomes:
            assert outcomes == {"update", "REVISION_CONFLICT"}
            assert list(map(tuple, rows)) == [(1, 0, None), (2, 1, None)]
        else:
            assert outcomes == {"archive", "CONFLICT"}
            assert len(rows) == 1 and rows[0]["is_latest"] and rows[0]["archived_at"]


def test_reference_counts_come_from_registered_exact_revision_and_finished_tombstones(tmp_path):
    with open_database(tmp_path / "subject.db") as db:
        store = TemplateFixture(db)
        project = Projects(db).create("owner", request_id="project", name="project").value
        first = store.create("owner", request_id="id", config=CONFIG).value
        ref = first["template_id"]
        store.update(template_id=ref, expected_revision=1, config={"title": "current"})
        agents = SQLiteCreationStore(db)
        for index, revision in enumerate([1, 1, 1, 2, 2, 2], 1):
            request = ProjectAgentCreateInputDTO(
                f"a{index}", project["project_id"], ref, revision, f"agent{index}"
            )
            accepted = agents.accept("owner", request)
            assert accepted.created and accepted.relation is None
            if index == 6:
                continue
            intent = accepted.intent
            receipt = CoreReceipt(intent.payload.request_id, str(index) * 32, "EFFECT_OCCURRED")
            assert agents.register(intent, receipt).changed
            assert not agents.register(intent, receipt).changed
        db.execute("UPDATE project_agents SET archived=1 WHERE agent_id=?", ("1" * 32,))
        db.executemany(
            "INSERT INTO agent_deletions(agent_id,finished) VALUES (?,?)",
            [("2" * 32, 0), ("3" * 32, 1), ("4" * 32, 1)],
        )
        db.execute("UPDATE agent_templates SET reference_count=77")
        archived = store.archive(template_id=ref, expected_revision=2).value
        assert archived["reference_count"] == 1
        assert store.create("owner", request_id="id", config=CONFIG).value == first
        db.execute("PRAGMA query_only=ON")
        before = db.total_changes
        counts = []
        db.set_trace_callback(lambda sql: counts.append(sql) if "project_agents" in sql else None)
        page = store.revisions(template_id=ref)
        assert len(counts) == 1
        assert [i["reference_count"] for i in page["items"]] == [1, 2]
        assert all(i["archived_at"] == archived["archived_at"] for i in page["items"])
        assert store.list(include_history=True, include_archived=True) == page
        for item in page["items"]:
            detail = store.get(template_id=ref, revision=item["revision"])
            assert item["reference_count"] == detail["reference_count"]
        assert db.total_changes == before
        assert {r[0] for r in db.execute("SELECT reference_count FROM agent_templates")} == {77}
