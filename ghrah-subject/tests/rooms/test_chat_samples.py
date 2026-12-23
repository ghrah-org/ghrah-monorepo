"""以两个真实数据库核对单目标、旧历史、等待与轮次控制的业务回执。"""

import json
from base64 import b64decode
from dataclasses import asdict

from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint, ToolCall
from ghrah.legacy.agents.service.ask import ASK
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import RoomAddress
from ghrah.legacy.communication.submission import Submission

STATUS = {
    "agent_id",
    "branch_id",
    "turn_id",
    "delivery_id",
    "instance_id",
    "generation",
    "purpose",
    "target_turn_id",
    "iteration",
    "position",
    "state",
    "pause_mode",
    "error",
}
TURN = STATUS | {
    "sequence",
    "message_id",
    "client_request_id",
    "sender_branch_id",
    "sender_turn_id",
    "text",
    "blocks",
    "submitted_at",
    "started_at",
    "finished_at",
    "reply",
}
APPEND = ["room_message_append"]
READ = ["room_transcript_read"]
ARCHIVE = ["room_history_archive"]
RESPOND = ["room_input_respond"]


async def _send(host, key, text, **extra):
    sample = host.sample
    body = {**sample.target, "client_request_id": key, "text": text, **extra}
    receipt = await host.request("room_chat_send", body, changed=True, calls=APPEND)
    assert set(receipt) == {
        "message_id",
        "client_request_id",
        "created",
        "deliveries",
        "branch_head",
    }
    assert receipt["created"] is True and receipt["client_request_id"] == key
    assert set(receipt["branch_head"]) == {"branch_id", "head_node_id"}
    assert receipt["branch_head"]["branch_id"] == sample.branch
    (delivery,) = receipt["deliveries"]
    assert delivery["sequence"].isdecimal() and int(delivery["sequence"]) > 0
    assert delivery == {
        "agent_id": sample.agent,
        "branch_id": sample.branch,
        "delivery_id": delivery["delivery_id"],
        "sequence": delivery["sequence"],
        "purpose": extra.get("purpose", "task"),
        "target_turn_id": extra.get("target_turn_id"),
        "state": "pending",
        "turn_id": None,
        "position": None,
        "iteration": None,
        "error": None,
    }
    assert host.rows(
        "SELECT room_id,agent_id,branch_id,message_id,delivery_id,turn_id "
        "FROM room_turns WHERE client_request_id=?",
        key,
    ) == [
        (
            sample.room,
            sample.agent,
            sample.branch,
            receipt["message_id"],
            delivery["delivery_id"],
            None,
        )
    ]
    return receipt


async def _page(host, **params):
    result = await host.request("room_chat_read", {**host.sample.scope, **params}, calls=READ)
    assert result == {
        **host.sample.scope,
        "title": "甲室",
        "read_only": False,
        "attachments_enabled": True,
        "human_input_enabled": True,
        "turns": result["turns"],
        "next_before": result["next_before"],
        "archive_through": result["archive_through"],
    }
    return result


async def test_queued_send_retry_supplement_and_history(host, sample, core):
    async with host.running():
        await host.join()
        first = await _send(host, "first", "任务")
        body = {**sample.target, "client_request_id": "first", "text": "任务"}
        assert await host.request("room_chat_send", body, calls=APPEND) == {
            **first,
            "created": False,
        }
        await host.request(
            "room_chat_send", {**body, "text": "不同"}, calls=APPEND, error="IDEMPOTENCY_CONFLICT"
        )
        await host.request(
            "room_chat_send", {**body, "branch_id": sample.branch}, error="IDEMPOTENCY_CONFLICT"
        )
        await host.request(
            "room_chat_send",
            {**body, "client_request_id": "bad", "text": ""},
            error="INVALID_ARGUMENT",
        )
        assert host.rows("SELECT client_request_id FROM room_turns") == [("first",)]
        run = core.agents.attach_run(sample.agent, "run")
        claim = core.messages.claim(run)
        turn_id = claim.turn.turn_id
        assert claim.turn.delivery.delivery_id == first["deliveries"][0]["delivery_id"]
        await host.request(
            "room_chat_send",
            {
                **body,
                "client_request_id": "wrong-turn",
                "purpose": "targeted",
                "target_turn_id": "unknown",
            },
            calls=APPEND,
            error="TURN_NOT_FOUND",
        )
        assert not host.rows("SELECT 1 FROM room_turns WHERE client_request_id='wrong-turn'")
        supplement = await _send(host, "extra", "补充", purpose="supplement")
        await _send(host, "queued", "后续")
        extra = supplement["deliveries"][0]["delivery_id"]
        core.messages.consume_supplements(
            claim, (extra,), iteration=1, expected_head=core.action_chains.head(claim.turn)
        )
        await host.request(
            "project_agent_turn_abort",
            {
                **sample.target,
                "branch_id": sample.branch,
                "turn_id": turn_id,
                "delivery_id": extra,
                "request_id": "not-trigger",
                "instance_id": "run",
                "generation": 1,
            },
            calls=["agent_turn_abort"],
            error="TURN_NOT_FOUND",
        )
        core.messages.complete(claim, "答复")
    async with host.running():
        page = await _page(host)
        assert (page["archive_through"], page["next_before"]) == ("0", None)
        turns = page["turns"]
        assert [t["text"] for t in turns] == ["任务", "补充", "后续"]
        assert [t["position"] for t in turns] == [0, 1, None]
        assert [t["turn_id"] for t in turns] == [turn_id, turn_id, None]
        assert turns[0]["reply"]["text"] == "答复" and turns[1]["reply"] is None
        for item in turns:
            assert set(item) == TURN | {"room_id", "agent_name"}
            assert (item["agent_name"], item["room_id"]) == ("registered", sample.room)
        assert host.rows(
            "SELECT client_request_id,turn_id FROM room_turns ORDER BY client_request_id"
        ) == [("extra", None), ("first", None), ("queued", None)]
        assert core.messages.claim(run).turn.message.text == "后续"


async def test_detail_chunks_version_and_wrong_room(host, sample):
    async with host.running():
        await host.join()
        text = "审批内容" * 3500
        receipt = await _send(host, "long", text)
        (item,) = (await _page(host, summary=True))["turns"]
        assert item["text"] == text[:128] + "…" and item["detail_pending"] is True
        assert set(item) == (TURN - {"blocks", "sender_branch_id", "sender_turn_id"}) | {
            "room_id",
            "agent_name",
            "detail_pending",
        }
        detail = {
            "agent_id": sample.agent,
            "delivery_id": receipt["deliveries"][0]["delivery_id"],
            "offset": 0,
        }
        args = {**sample.scope, "detail": detail}
        await host.request("room_chat_read", {**args, "summary": True}, error="INVALID_ARGUMENT")
        await host.request("room_chat_read", {**args, "room_id": sample.other}, error="NOT_FOUND")
        first = await host.request("room_chat_read", args, calls=READ)
        assert first["offset"] == 0 and first["next_offset"] == 24576
        next_args = {**detail, "offset": 24576}
        await host.request(
            "room_chat_read",
            {**args, "detail": {**next_args, "version": "wrong"}},
            calls=READ,
            error="STALE_REFERENCE",
        )
        last = await host.request(
            "room_chat_read",
            {**args, "detail": {**next_args, "version": first["version"]}},
            calls=READ,
        )
        assert last["offset"] == 24576 and last["next_offset"] is None
        assert last["version"] == first["version"]
        assert set(first) == set(last) == {"data", "version", "offset", "next_offset"}
        turn = json.loads(b64decode(first["data"]) + b64decode(last["data"]))
        assert set(turn) == TURN | {"room_id"}
        assert (turn["text"], turn["room_id"]) == (text, sample.room)
        assert host.rows("SELECT turn_id FROM room_turns") == [(None,)]


async def test_complete_batch_archive_and_room_archive_are_independent(host, sample, core):
    # 第二个收件人也须有同项目登记，直接复用已登记、已归档的身份。
    agents = (sample.agent, sample.archived)
    targets = tuple(core.messages.default_target(agent) for agent in agents)
    runs = [core.agents.attach_run(agent, "run-" + agent) for agent in agents]
    for n in range(11):
        core.messages.accept_external_many(
            "viewer", targets, Submission(f"batch-{n}", str(n)), room=RoomAddress(**sample.scope)
        )
        for run in runs:
            core.messages.complete(core.messages.claim(run), "已完成")
    async with host.running():
        assert await host.request(
            "room_chat_archive_history", sample.scope, changed=True, calls=ARCHIVE
        ) == {"changed": True}
        assert await host.request("room_chat_archive_history", sample.scope, calls=ARCHIVE) == {
            "changed": False
        }
        page = await _page(host)
        assert (page["archive_through"], page["next_before"]) == ("2", "3")
        assert len(page["turns"]) == 20
        earlier = await _page(host, before="3")
        assert [(t["text"], t["agent_id"]) for t in earlier["turns"]] == [("0", a) for a in agents]
        assert earlier["next_before"] is None
        assert not host.rows("SELECT 1 FROM room_turns")
        await host.request(
            "room_archive", {**sample.scope, "expected_revision": 0}, changed=True, revision=1
        )
        await host.request("room_chat_archive_history", sample.scope, error="ROOM_READ_ONLY")
        assert core.messages.room_archive_through(RoomAddress(**sample.scope)) == 2


async def test_pause_resume_abort_without_transcript(host, sample, core):
    async with host.running():
        await host.join()
        await host.join(scope={**sample.target, "room_id": sample.other})
        receipt = await _send(host, "work", "处理")
        run = core.agents.attach_run(sample.agent, "running")
        claim = core.messages.claim(run)
        delivery = receipt["deliveries"][0]["delivery_id"]
        target = {
            **sample.target,
            "branch_id": sample.branch,
            "turn_id": claim.turn.turn_id,
            "delivery_id": delivery,
            "generation": 1,
        }
        pause = {**target, "request_id": "pause", "instance_id": "running", "mode": "soft"}
        await host.request(
            "project_agent_turn_pause", {**pause, "room_id": sample.other}, error="TURN_NOT_FOUND"
        )
        await host.request(
            "project_agent_turn_resume",
            {**target, "request_id": "early"},
            calls=["agent_turn_resume"],
            error="TURN_NOT_PAUSED",
        )
        assert host.rows("SELECT turn_id FROM room_turns") == [(None,)]
        paused = await host.request(
            "project_agent_turn_pause", pause, changed=True, calls=["agent_turn_pause"]
        )
        assert set(paused) == TURN | {"changed", "room_id"}
        assert (paused["changed"], paused["state"], paused["pause_mode"]) == (
            True,
            "pausing",
            "soft",
        )
        assert (paused["delivery_id"], paused["room_id"]) == (delivery, sample.room)
        assert host.rows("SELECT turn_id FROM room_turns") == [(None,)]
        checkpoint = ExecutionCheckpoint([claim.turn.message.prompt()])
        core.messages.controls.suspend(claim, core.action_chains.head(claim.turn), checkpoint)
    async with host.running():
        resumed = await host.request(
            "project_agent_turn_resume",
            {**target, "request_id": "resume"},
            changed=True,
            calls=["agent_turn_resume"],
        )
        assert set(resumed) == set(paused)
        assert resumed["state"] == "resume_queued" and resumed["changed"] is True
        renewed = core.messages.claim(run)
        assert (
            renewed.turn.turn_id == claim.turn.turn_id
            and renewed.turn.delivery.execution_generation == 2
        )
        abort = {**target, "request_id": "abort", "instance_id": "running"}
        await host.request(
            "project_agent_turn_abort", abort, calls=["agent_turn_abort"], error="STALE_DELIVERY"
        )
        abort["generation"] = 2
        stopped = await host.request(
            "project_agent_turn_abort", abort, changed=True, calls=["agent_turn_abort"]
        )
        assert set(stopped) == set(paused)
        assert (stopped["state"], stopped["error"], stopped["generation"]) == (
            "interrupted",
            "TURN_ABORTED",
            2,
        )
        assert await host.request(
            "project_agent_turn_abort", abort, calls=["agent_turn_abort"]
        ) == {**stopped, "changed": False}
        assert (
            core.messages.delivery(sample.agent, delivery).delivery.control_state == "interrupted"
        )
        assert "room_transcript_read" not in host.calls


async def test_human_input_responds_to_original_wait_once(host, sample, core):
    questions = [{"id": "text", "prompt": "补充什么？", "kind": "text"}]

    class Model:
        supports_tool_calls = supports_conversation = managed_tool_calls = True

        async def step_for_turn(self, inputs, tools, call_id):
            return MeteredReply(
                call_id,
                "endpoint",
                "model",
                None,
                None,
                None,
                (ToolCall("original-call", "ask", {"questions": questions}),),
            )

    async def available(kind):
        return kind == "ask"

    for ref in (ASK, ToolRef("ghrah.core", "0.1.0", "conversation")):
        core.abilities.grant(sample.agent, ref)
    core.abilities.bind(sample.agent, "ask", ASK)
    snapshot = core.contexts.configuration(sample.agent, sample.branch)
    core.contexts.configure(
        sample.agent,
        sample.branch,
        snapshot["head_node_id"],
        {
            **snapshot["configuration"],
            "abilities": [asdict(ASK)],
            "tool_mode": "override",
            "bindings": [{"name": "ask", "ref": asdict(ASK)}],
        },
        "select-ask",
    )
    async with host.running():
        await host.join()
        await host.join(scope={**sample.target, "room_id": sample.other})
        await _send(host, "ask", "询问")
        run = core.agents.attach_run(sample.agent, "running")
        claim = core.claim_next(run, 1)
        parked = await core.run_claim(claim, Model(), TurnSignal(), human_input=available)
        assert parked.delivery.error == "WAITING_HUMAN_INPUT"
        (item,) = (await _page(host))["turns"]
        wait = item["human_input"]
        assert (
            set(wait) == {"questions", "request_id", "expires_at"}
            and wait["questions"] == questions
        )
        args = {
            **sample.target,
            "request_id": wait["request_id"],
            "answers": [{"id": "text", "text": "说明"}],
        }
        await host.request(
            "room_human_input_respond",
            {**args, "room_id": sample.other},
            calls=RESPOND,
            error="NOT_FOUND",
        )
        await host.request(
            "room_human_input_respond",
            {**args, "answers": []},
            calls=RESPOND,
            error="INVALID_ARGUMENT",
        )
    async with host.running():
        expected = {"request_id": wait["request_id"], "status": "responded"}
        assert (
            await host.request("room_human_input_respond", args, changed=True, calls=RESPOND)
            == expected
        )
        assert await host.request("room_human_input_respond", args, calls=RESPOND) == expected
        await host.request(
            "room_human_input_respond",
            {**args, "answers": None},
            calls=RESPOND,
            error="IDEMPOTENCY_CONFLICT",
        )
        assert host.rows("SELECT turn_id FROM room_turns") == [(None,)]
        assert (
            core.messages.turn(sample.agent, claim.turn.turn_id).delivery.control_state
            == "resume_queued"
        )
        assert "human_input" not in (await _page(host))["turns"][0]
