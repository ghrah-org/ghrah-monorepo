"""从项目入口验证受理、事务外派发、效果证据与同号恢复。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from creation_fixture import creation_dispatcher
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.entity.common import StorageError, SubjectError
from ghrah_subject.projects import Projects
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.serialization import encode
from template_fixture import TemplateFixture

AGENT = "c" * 32
CTX = ProviderContext("owner", "session", None, None, "project", "/browser", "call", 123.0)


@pytest.fixture
def endpoint(creation, tmp_path):
    db, request = creation
    caller = AsyncMock()
    caller.open.return_value = "handle"
    caller.invoke.return_value = "invocation"
    protocol = ProjectProtocol(
        db,
        data_dir=tmp_path,
        dispatcher=creation_dispatcher(db, caller),
        agent_management=(caller, "core", {"path": "", "token": ""}),
    )

    async def create(**changes):
        return await protocol.invoke(
            "/browser", CTX, "project_agent_create", {**encode(request), **changes}
        )

    try:
        yield caller, create
    finally:
        protocol.appearance.close()
        protocol.attachments.close()


def success(db, *, effect="PROVIDER_REPORTED_EFFECT"):
    key = db.execute("SELECT core_request_id FROM agent_creations").fetchone()[0]
    return CallResult(
        "invocation", "SUCCESS", "DISPATCHED", effect, {"request_id": key, "agent_id": AGENT}, None
    )


async def test_concurrent_identical_calls_share_dispatch_and_reject_conflict(
    creation, endpoint, tmp_path
):
    db, request = creation
    caller, create = endpoint
    sent, release = asyncio.Event(), asyncio.Event()

    async def wait(invocation):
        assert not db.in_transaction
        with closing(sqlite3.connect(tmp_path / "project.sqlite3", timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")
            row = other.execute(
                "SELECT request_id,core_request_id,payload,agent_id FROM agent_creations"
            ).fetchone()
            assert row[0] == request.request_id and row[1] != request.request_id and row[3] is None
            caller.invoke.assert_awaited_once_with(
                "handle", "agent_create", json.loads(row[2]), deadline=CTX.deadline
            )
        sent.set()
        await release.wait()
        return success(db)

    caller.wait.side_effect = wait
    async with asyncio.timeout(3), asyncio.TaskGroup() as group:
        first = group.create_task(create())
        await sent.wait()
        joined = group.create_task(create())
        await asyncio.sleep(0)
        with pytest.raises(SubjectError) as exc:
            await create(name="改名")
        assert exc.value.code == "IDEMPOTENCY_CONFLICT"
        assert not joined.done()
        release.set()
    assert first.result().changed and not joined.result().changed
    replay = await create()
    assert not replay.changed and replay.value == joined.result().value == first.result().value
    caller.open.assert_awaited_once_with("core", actions=["agent_create"])
    assert caller.close.await_args_list == [call("invocation"), call("handle")]


@pytest.mark.parametrize("target", ["project", "template"])
@pytest.mark.parametrize("when", ["before_accept", "opening", "after_send"])
async def test_archive_interleavings(creation, endpoint, target, when):
    db, request = creation
    caller, create = endpoint

    def archive():
        assert not db.in_transaction
        if target == "project":
            Projects(db).archive(project_id=request.project_id, expected_revision=0)
        else:
            TemplateFixture(db).archive(template_id=request.template_id, expected_revision=2)

    if when == "before_accept":
        archive()
        with pytest.raises(SubjectError) as exc:
            await create()
        assert exc.value.code == target.upper() + "_ARCHIVED"
        assert not db.execute("SELECT 1 FROM agent_creations").fetchall()
        caller.open.assert_not_awaited()
    elif when == "opening":

        def opening(*args, **kwargs):
            archive()
            return "handle"

        caller.open.side_effect = opening
        for effect in ("EFFECT_OCCURRED", "NO_EFFECT"):
            with pytest.raises(ProviderFault) as pending:
                await create()
            assert pending.value.code == "CREATION_PENDING" and pending.value.effect == effect
        caller.invoke.assert_not_awaited()
        caller.close.assert_awaited_once_with("handle")
    else:

        def wait(invocation):
            archive()
            return success(db)

        caller.wait.side_effect = wait
        result = await create()
        assert result.changed and result.value["agent_id"] == AGENT
        assert not (await create()).changed
        caller.invoke.assert_awaited_once()


@pytest.mark.parametrize(
    "fault", ["reject", "disconnect", "wrong_request", "wrong_id", "delivery", "register"]
)
async def test_post_accept_evidence_and_immutable_replay(creation, endpoint, fault):
    db, request = creation
    caller, create = endpoint

    def fail(invocation):
        if fault == "disconnect":
            raise OSError("断开")
        if fault == "reject":
            return CallResult(
                invocation,
                "FAILED",
                "DISPATCHED",
                "PROVIDER_REPORTED_NO_EFFECT",
                None,
                SimpleNamespace(code="ABILITY_UNAVAILABLE", message="能力不可用"),
            )
        if fault == "delivery":
            return CallResult(
                invocation,
                "FAILED",
                "DISPATCHED",
                "PROVIDER_REPORTED_EFFECT",
                None,
                None,
                "RESULT_EXPIRED",
            )
        result = success(db, effect="UNKNOWN")
        if fault == "wrong_request":
            result.value["request_id"] = request.request_id
        elif fault == "wrong_id":
            result.value["agent_id"] = "bad"
        return result

    if fault == "register":
        db.execute("""CREATE TRIGGER fail_backfill BEFORE UPDATE ON agent_creations
            BEGIN SELECT RAISE(ABORT,'中断'); END""")
    caller.wait.side_effect = fail
    for expected in [
        "EFFECT_OCCURRED",
        {"reject": "NO_EFFECT", "delivery": "EFFECT_OCCURRED"}.get(fault, "UNKNOWN"),
    ]:
        with pytest.raises(ProviderFault) as exc:
            await create()
        assert exc.value.code == (
            "ABILITY_UNAVAILABLE" if fault == "reject" else "CREATION_PENDING"
        )
        assert exc.value.effect == expected
        assert not db.execute("SELECT 1 FROM project_agents").fetchall()
        assert db.execute("SELECT agent_id FROM agent_creations").fetchone()[0] is None
    db.execute("DROP TRIGGER IF EXISTS fail_backfill")
    caller.wait.side_effect = None
    caller.wait.return_value = success(db, effect="PROVIDER_REPORTED_NO_EFFECT")
    assert (await create()).changed
    assert caller.invoke.await_args_list == [caller.invoke.await_args] * 3
    assert caller.close.await_args_list == [call("invocation"), call("handle")] * 3


async def test_rollback_of_first_intent_never_reaches_core(creation, endpoint):
    db, _ = creation
    caller, create = endpoint
    db.execute("""CREATE TRIGGER fail_accept AFTER INSERT ON agent_creations
        BEGIN SELECT RAISE(ABORT,'受理中断'); END""")
    with pytest.raises(StorageError) as failure:
        await create()
    assert isinstance(failure.value.__cause__, sqlite3.IntegrityError)
    assert not db.in_transaction
    assert not db.execute("SELECT 1 FROM agent_creations").fetchall()
    caller.open.assert_not_awaited()
