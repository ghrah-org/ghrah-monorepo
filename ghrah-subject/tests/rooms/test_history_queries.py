"""同一条投递在读库、旧历史、详情分块、Agent 及控制视图中的归属。"""

import json
import sqlite3
from base64 import b64decode
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from ghrah.legacy.communication.records import DeliveryClaim, RoomAddress
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import Core
from ghrah_kernel.provider import ProviderResult
from ghrah_subject.entity.common import CallContext, SubjectError
from ghrah_subject.entity.room_history import RoomChatReadInputDTO, SummaryPage, Transcript
from ghrah_subject.project_agents import AgentControl
from ghrah_subject.service.room_history.queries import RoomHistoryQueries, TurnOrigins
from jsonschema import Draft202012Validator

from . import host as harness
from .conftest import Sample
from .test_chat_samples import READ, TURN, _send

ACTION = "room_chat_read"
SPEC = Path(__file__).resolve().parents[2] / "protocol/subject/project/room_chat_read.yaml"


def _claim(core: Core, sample: Sample) -> DeliveryClaim:
    run = core.agents.attach_run(sample.agent, "running")
    claim = core.messages.claim(run)
    assert claim is not None
    return claim


async def test_all_read_paths_leave_unknown_turn_empty_after_restart(
    host: harness.SubjectHarness, sample: Sample, core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第一次使用实际轮次时主库只有消息和投递号，所有查询使用同一只读连接。"""
    async with host.running():
        await host.join()
        await host.join(scope={**sample.target, "room_id": sample.other})
        receipt = await _send(host, "start", "执行")
        claim = _claim(core, sample)
    current = claim.turn
    delivery = receipt["deliveries"][0]["delivery_id"]
    spec = yaml.safe_load(SPEC.read_text())
    for schema in ("input", "output"):
        Draft202012Validator.check_schema(spec[schema])
    validate = Draft202012Validator(spec["output"]).validate
    Draft202012Validator(spec["input"]).validate(spec["example"])
    assert spec["kind"] == "query" and spec["http"][0]["path"] == "/api/project-room/transcript"
    with closing(
        sqlite3.connect(sample.path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        monkeypatch.setattr(harness.entry, "open_database", lambda path: nullcontext(db))
        monkeypatch.setattr(
            AgentControl,
            "request",
            AsyncMock(return_value={"phase": "ready", "instance_id": "running"}),
        )
        before = db.total_changes, tuple(db.iterdump())
        for _ in range(2):
            async with host.running():
                scope = {"project_id": sample.project, "agent_id": sample.agent}
                detail = await host.request("project_agent_get", scope, calls=["agent_get"])
                (turn,) = detail["runtime"]["active_turns"]
                assert (turn["room_id"], turn["delivery_id"], turn["turn_id"]) == (
                    sample.room,
                    delivery,
                    current.turn_id,
                )
                target = {**sample.target, "branch_id": sample.branch}
                probe = await host.request(
                    "project_agent_turn_pause", target, calls=["agent_turn_pause"]
                )
                assert probe == {**turn, "changed": False}
                assert await host.request(
                    "project_agent_turn_pause",
                    {**target, "room_id": sample.other},
                    calls=["agent_turn_pause"],
                ) == {"state": "idle", "changed": False}
                assert "room_transcript_read" not in host.calls
                path = f"/projects/{sample.project}/rooms/{sample.room}"
                for summary in (False, True):
                    page = await host.request(ACTION, {"summary": summary}, calls=READ, path=path)
                    validate(page)
                    (item,) = page["turns"]
                    assert (item["delivery_id"], item["turn_id"]) == (delivery, current.turn_id)
                    assert item.get("detail_pending", False) == summary
                for key, ref in (("turn_id", current.turn_id), ("delivery_id", delivery)):
                    request = {"agent_id": sample.agent, key: ref, "offset": 0}
                    result = await host.request(
                        ACTION, {**sample.scope, "detail": request}, calls=READ
                    )
                    validate(result)
                    decoded = json.loads(b64decode(result["data"], validate=True))
                    assert set(decoded) == TURN | {"room_id"}
                    assert (
                        decoded["room_id"] == sample.room
                        and decoded["message_id"] == receipt["message_id"]
                    )
                    assert (
                        decoded["delivery_id"] == delivery and decoded["turn_id"] == current.turn_id
                    )
                host.calls.clear()
                assert db.execute("SELECT turn_id FROM room_turns").fetchone()[0] is None
                assert (db.total_changes, tuple(db.iterdump())) == before


async def test_page_uses_declared_fields_and_rejects_wrong_room(
    host: harness.SubjectHarness, sample: Sample, core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    """受信来源的额外字段不能替换本地标题、展示权限和嵌套公开结构。"""
    async with host.running():
        await host.join()
        await _send(host, "task", "测试")
        core.messages.complete(_claim(core, sample), "答复")
        original = host.messages.invoke
        changes = {}

        def read(action, args):
            assert action == "room_transcript_read"
            value = original(action, args).value
            value.update(
                title="伪造",
                read_only=True,
                attachments_enabled=False,
                human_input_enabled=False,
                private_probe="hidden",
            )
            (item,) = value["turns"]
            item.update(agent_name="伪造", private_probe="hidden")
            item["reply"]["internal"] = "hidden"
            item["blocks"] = [{"type": "text", "text": "测试", "internal": "hidden"}]
            item["tool_calls"] = [
                {
                    "call_id": "1",
                    "name": "tool",
                    "state": "completed",
                    "error": None,
                    "internal": "hidden",
                    "target_ref": {
                        "package": "p",
                        "version": "v",
                        "member": "m",
                        "secret": "hidden",
                    },
                }
            ]
            item.update(changes)
            return ProviderResult(value, "NO_EFFECT")

        monkeypatch.setattr(host.messages, "invoke", read)
        page = await host.request(ACTION, sample.scope, calls=READ)
        assert page["title"] == "甲室" and not page["read_only"]
        assert page["attachments_enabled"] and page["human_input_enabled"]
        assert "hidden" not in json.dumps(page)
        assert page["turns"][0]["agent_name"] == "registered"
        assert page["turns"][0]["tool_calls"][0]["target_ref"]["member"] == "m"
        for key, bad in (
            ("room_id", sample.other),
            ("agent_id", sample.outsider),
            ("message_id", "a" * 32),
            ("branch_id", "b" * 32),
        ):
            changes.clear()
            changes[key] = bad
            await host.request(ACTION, sample.scope, calls=READ, error="NOT_FOUND")


async def test_detail_validation_precedes_core(
    host: harness.SubjectHarness, sample: Sample
) -> None:
    """目标二选一，非首块必须有版本，禁止跨项目或混用分页。"""
    detail = {"agent_id": sample.agent, "turn_id": "c" * 32, "offset": 0}
    schema = Draft202012Validator(yaml.safe_load(SPEC.read_text())["input"])
    async with host.running():
        for params in (
            {"before": 12},
            {"before": "１２"},
            {"before": "0" * 20},
            {"summary": 1},
            {"private": True},
            {"detail": detail, "summary": True},
            {"detail": detail, "before": "12"},
            {"detail": {**detail, "delivery_id": "b" * 32}},
            {"detail": {**detail, "offset": 1}},
            {"detail": {**detail, "offset": True}},
            {"detail": {**detail, "offset": -1}},
            {"detail": {**detail, "principal": "forged"}},
            {"detail": {"agent_id": sample.agent, "offset": 0}},
        ):
            args = {**sample.scope, **params}
            assert not schema.is_valid(args)
            await host.request(ACTION, args, error="INVALID_ARGUMENT")
        await host.request(
            ACTION,
            {**sample.scope, "detail": {**detail, "agent_id": sample.outsider}},
            error="NOT_FOUND",
        )


async def test_missing_receipt_never_grants_control_or_confirms_on_read(
    host: harness.SubjectHarness, sample: Sample, core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只有预留时可从原室回读 Core 历史，不能由此控制或为 Agent 推测室号。"""
    async with host.running():
        await host.join()
        scope = sample.scope
        with closing(sqlite3.connect(sample.path, isolation_level=None)) as db:
            db.execute(
                "INSERT INTO room_turns(client_request_id,room_id,agent_id,branch_id,explicit) "
                "VALUES(?,?,?,?,0)",
                ("lost", sample.room, sample.agent, sample.branch),
            )
        core.messages.accept_external_many(
            "project-room-viewer",
            (core.messages.default_target(sample.agent),),
            Submission("lost", "已受理"),
            room=RoomAddress(**scope),
        )
        turn = _claim(core, sample).turn
        monkeypatch.setattr(
            AgentControl,
            "request",
            AsyncMock(return_value={"phase": "ready", "instance_id": "running"}),
        )
        agent = await host.request(
            "project_agent_get",
            {"project_id": sample.project, "agent_id": sample.agent},
            calls=["agent_get"],
        )
        assert agent["runtime"]["active_turns"][0]["room_id"] is None
        (item,) = (await host.request(ACTION, scope, calls=READ))["turns"]
        assert item["turn_id"] == turn.turn_id
        query = {**sample.target, "branch_id": sample.branch}
        assert await host.request(
            "project_agent_turn_pause", query, calls=["agent_turn_pause"]
        ) == {"state": "idle", "changed": False}
        await host.request(
            "project_agent_turn_abort",
            {
                **query,
                "turn_id": turn.turn_id,
                "delivery_id": item["delivery_id"],
                "request_id": "abort",
                "instance_id": "running",
                "generation": 1,
            },
            error="TURN_NOT_FOUND",
        )
        await host.request(
            ACTION,
            {
                **scope,
                "room_id": sample.other,
                "detail": {"agent_id": sample.agent, "turn_id": turn.turn_id, "offset": 0},
            },
            calls=READ,
            error="NOT_FOUND",
        )
        assert host.rows("SELECT message_id,delivery_id,turn_id FROM room_turns") == [
            (None, None, None)
        ]
        assert "room_message_append" not in host.calls


async def test_conflicting_stored_turn_hides_probe_and_rejects_control_before_core(
    host: harness.SubjectHarness, sample: Sample, core: Core
) -> None:
    """已绑定的旧轮次不能被另一个实际轮次覆盖，也不为分支探测提供来源。"""
    async with host.running():
        await host.join()
        await _send(host, "original", "执行")
        turn = _claim(core, sample).turn
        with closing(sqlite3.connect(sample.path, isolation_level=None)) as db:
            db.execute("UPDATE room_turns SET turn_id=?", ("f" * 32,))
        scope = {**sample.target, "branch_id": sample.branch}
        await host.request(
            "project_agent_turn_abort",
            {
                **scope,
                "request_id": "bad",
                "turn_id": turn.turn_id,
                "delivery_id": turn.delivery.delivery_id,
                "instance_id": "running",
                "generation": 1,
            },
            error="TURN_NOT_FOUND",
        )
        assert await host.request(
            "project_agent_turn_pause", scope, calls=["agent_turn_pause"]
        ) == {"state": "idle", "changed": False}
        await host.request(ACTION, sample.scope, calls=READ, error="NOT_FOUND")
        assert host.rows("SELECT turn_id FROM room_turns") == [("f" * 32,)]


async def test_version_changes_between_detail_blocks(
    host: harness.SubjectHarness, sample: Sample, core: Core
) -> None:
    """实际领取改变轮次版本，旧块不再可续读。"""
    async with host.running():
        await host.join()
        text = "内容" * 5500
        receipt = await _send(host, "large", text)
        detail = {
            "agent_id": sample.agent,
            "delivery_id": receipt["deliveries"][0]["delivery_id"],
            "offset": 0,
        }

        async def read(params, error=None):
            return await host.request(
                ACTION, {**sample.scope, "detail": params}, calls=READ, error=error
            )

        old = await read(detail)
        claim = _claim(core, sample)
        assert old["next_offset"]
        await read(
            {**detail, "offset": old["next_offset"], "version": old["version"]}, "STALE_REFERENCE"
        )
        first = await read(detail)
        assert first["version"] != old["version"]
        last = await read({**detail, "offset": first["next_offset"], "version": first["version"]})
        assert last["next_offset"] is None
        value = json.loads(b64decode(first["data"]) + b64decode(last["data"]))
        assert (value["turn_id"], value["room_id"], value["text"]) == (
            claim.turn.turn_id,
            sample.room,
            text,
        )
        assert host.rows("SELECT turn_id FROM room_turns") == [(None,)]


async def test_memory_reader_forwards_deadline_and_never_resubmits_on_error() -> None:
    """只读端口可独立运行，Core 暂不可用时既不合成历史也不重发请求。"""
    ctx = CallContext("observer", "/browser", "history", 123.5)
    request = RoomChatReadInputDTO("a" * 32, "b" * 32, before="090", summary=True)
    reader = Mock(spec_set=["room", "name", "origin"])
    reader.room.return_value = ("历史", True)
    core = AsyncMock(spec_set=["read"])
    core.read = AsyncMock(
        side_effect=[Transcript((), "050", "49"), SubjectError("CORE_UNAVAILABLE", "历史未确认")]
    )
    queries = RoomHistoryQueries(TurnOrigins(reader), core, False, False)
    page = (await queries.read(ctx, request)).value
    assert isinstance(page, SummaryPage) and page.read_only
    assert (page.next_before, page.archive_through) == ("050", "49")
    core.read.assert_awaited_once_with(ctx, request)
    with pytest.raises(SubjectError, match="历史未确认"):
        await queries.read(ctx, request)
    assert core.read.await_count == 2
    reader.origin.assert_not_called()
