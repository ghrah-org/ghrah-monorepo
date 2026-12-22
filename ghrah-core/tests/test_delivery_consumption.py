"""验证投递先于轮次存在、补充仅采用一次，历史按真实消费顺序重建。"""

from contextlib import closing

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.entity.turn_state import ToolCall, ToolResult
from ghrah.legacy.communication.records import BranchTarget, RoomAddress
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError


async def test_tool_iteration_consumes_once_and_keeps_one_reply_after_restart(tmp_path):
    database = tmp_path / "core.db"
    tool = ToolRef("example", "1.0.0", "echo")
    extra = Submission("extra", "补充", purpose="supplement")

    async def echo(_run, arguments):
        receipt = core.messages.accept_external("viewer", target, extra)
        assert receipt.created and receipt.item.turn_id is None
        assert not core.messages.accept_external("viewer", target, extra).created
        return arguments["input"]

    class Model:
        supports_conversation = True
        calls = 0

        async def step(self, inputs, tools):
            self.calls += 1
            if self.calls == 1:
                assert inputs[-1].text == "开始"
                return ToolCall("echo-1", "echo", {"input": "原结果"})
            assert inputs[-2] == ToolResult("echo-1", "原结果")
            assert inputs[-1].text == "补充"
            return "已完成"

    with (
        open_core(database, templates=(AgentTemplate("test"),), tools={tool: echo}) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("甲", "test").agent_id
        target = core.messages.default_target(agent)
        core.abilities.catalog.install(
            AbilityPackage(tool.package, tool.version, (ToolSpec("echo", "回执"),))
        )
        core.abilities.grant(agent, tool)
        core.abilities.bind(agent, "echo", tool)
        core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
        run = core.agents.attach_run(agent, "run")
        accepted = core.messages.accept_external("viewer", target, Submission("one", "开始"))
        assert accepted.item.turn_id is None
        turn = await core.run_next(run, Model())
        assert turn.reply.text == "已完成"
        assert core.messages.claim(run) is None
        events = core.action_chains.events.history(agent)
        adopted = [e for e in events if e.kind == "message_adopted"]
        assert len(adopted) == 2
        assert adopted[1].batch_id == [e for e in events if e.kind == "model_requested"][1].batch_id
        assert adopted[1].cause_id == next(
            e.event_id
            for e in events
            if e.kind == "delivery_accepted" and e.delivery_id == adopted[1].delivery_id
        )
    with open_core(database) as core:
        replay = core.messages.accept_external("viewer", target, extra)
        assert not replay.created and replay.item.reply is None
        assert replay.item.turn_id == turn.turn_id and replay.item.delivery.position == 1
        assert replay.item.delivery.iteration == 1
        assert core.messages.turn(agent, turn.turn_id) == turn
        assert turn.reply.reply_to == accepted.item.message.message_id
        core.messages.accept_external("viewer", target, Submission("next", "继续"))
        claim = core.messages.claim(core.agents.attach_run(agent, "again"))
        assert [m.text for m in core.messages.context(claim)] == ["开始", "补充", "已完成"]


def test_branch_room_order_stale_generation_and_late_material(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("甲", "test").agent_id
        main = core.messages.default_target(agent)
        other, _ = core.contexts.create_branch(agent, "副", "create")
        peer = BranchTarget(agent, other["branch_id"])
        room = RoomAddress("project", "room")
        elsewhere = RoomAddress("project", "other")
        messages = core.messages

        def send(key, purpose="task", target=None, branch=main, scope=room):
            return messages.accept_external_many(
                "viewer",
                (branch,),
                Submission(key, key, purpose=purpose, target_turn_id=target),
                room=scope,
            ).deliveries[0]

        trigger = send("start")
        run = core.agents.attach_run(agent, "run")
        claim = messages.claim(run)
        turn_id = claim.turn.turn_id
        assert messages.delivery(agent, trigger.delivery.delivery_id) == claim.turn
        with pytest.raises(CoreError) as hidden:
            messages.external_message("viewer", turn_id=turn_id)
        assert hidden.value.code == "MESSAGE_NOT_FOUND"
        head = core.action_chains.head(claim.turn)
        a = send("first", "supplement")
        b = send("second", "targeted", turn_id)
        queued = send("independent")
        send("after", "supplement")
        cross = send("peer", "supplement", branch=peer)
        with pytest.raises(CoreError, match="目标分支"):
            send("wrong", "targeted", turn_id, peer)
        with pytest.raises(CoreError, match="目标分支"):
            send("wrong-room", "targeted", turn_id, scope=elsewhere)
        with pytest.raises(CoreError, match="请求编号"):
            send("first")
        assert messages.supplements(claim) == (a, b)

        def consume(*items):
            return messages.consume_supplements(
                claim, tuple(t.delivery.delivery_id for t in items), iteration=1, expected_head=head
            )

        for invalid in ((b, a), (a, cross), (a, queued), (a, a)):
            with pytest.raises(CoreError, match="补充"):
                consume(*invalid)
            assert core.action_chains.head(claim.turn) == head
        adopted = consume(a, b)
        assert adopted != head and consume(a, b) == adopted
        for position, item in enumerate((a, b), 1):
            actual = messages.delivery(agent, item.delivery.delivery_id)
            assert actual.turn_id == turn_id and actual.delivery.position == position
            assert actual.reply is None
        pending = send("unread", "targeted", turn_id)
        messages.complete(claim, "完成")
        with pytest.raises(CoreError, match="失去"):
            consume(a, b)
        late = send("late", "targeted", turn_id)
        for item in (pending, late):
            actual = messages.delivery(agent, item.delivery.delivery_id)
            assert actual.delivery.state == "failed" and actual.delivery.error == "TURN_ENDED"
            assert actual.turn_id is None
        for key in ("independent", "after", "peer"):
            next_claim = messages.claim(run)
            assert next_claim.turn.message.text == key
            assert next_claim.turn.turn_id != turn_id
            messages.complete(next_claim, "完成")
        assert messages.claim(run) is None


def test_provider_delivery_lookup_before_start_and_after_reopen(tmp_path):
    from ghrah.message_management import GET, SEND, MessageProvider

    database = tmp_path / "core.db"
    with open_core(database, templates=(AgentTemplate("test"),)) as core:
        agent, _ = core.agents.create_once(
            principal="owner",
            request_id="new",
            name="甲",
            fingerprint="new",
            template=AgentTemplate("test"),
        )
        target = core.messages.default_target(agent)
        port = MessageProvider(core)
        request = {
            "targets": [{"agent_id": agent, "branch_id": target.branch_id}],
            "client_request_id": "request",
            "text": "离线",
        }
        receipt = port.invoke("owner", SEND, request).value
        (delivery,) = receipt["deliveries"]
        query = {"delivery_id": delivery["delivery_id"]}
        assert delivery["turn_id"] is None and int(delivery["sequence"]) > 0
        assert port.invoke("owner", GET, query).value["delivery"]["text"] == "离线"
        with pytest.raises(CoreError, match="调用者"):
            port.invoke("other", GET, query)
    with open_core(database) as core:
        port = MessageProvider(core)
        assert port.invoke("owner", GET, query).value["deliveries"] == [delivery]
        run = core.agents.attach_run(agent, "run")
        turn = core.messages.complete(core.messages.claim(run), "回复")
        assert port.invoke("owner", GET, query).value["turn"]["turn_id"] == turn.turn_id
        replay = port.invoke("owner", SEND, request).value
        assert not replay["created"] and replay["message_id"] == receipt["message_id"]
        assert replay["deliveries"][0]["delivery_id"] == query["delivery_id"]
        assert replay["deliveries"][0]["turn_id"] == turn.turn_id
    with open_core(database) as core:
        port = MessageProvider(core)
        by_turn = port.invoke("owner", GET, {"turn_id": turn.turn_id})
        assert by_turn.reported_effect == "NO_EFFECT"
        assert by_turn.value == port.invoke("owner", GET, query).value
        assert by_turn.value["turn"]["reply"]["text"] == "回复"


def test_turn_receipt_only_returns_trigger_for_its_original_sender(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("甲", "test").agent_id
        target = core.messages.default_target(agent)
        other, _ = core.contexts.create_branch(agent, "副", "create")
        peer = BranchTarget(agent, other["branch_id"])
        messages = core.messages
        sent = messages.accept_external_many("owner", (target, peer), Submission("start", "原文"))
        run = core.agents.attach_run(agent, "run")
        claim = messages.claim(run)
        turn_id = claim.turn.turn_id
        original = claim.turn.delivery
        extra = messages.accept_external(
            "another",
            BranchTarget(agent, original.branch_id),
            Submission("extra", "补充", purpose="targeted", target_turn_id=turn_id),
        )
        messages.consume_supplements(
            claim,
            (extra.item.delivery.delivery_id,),
            iteration=1,
            expected_head=core.action_chains.head(claim.turn),
        )
        completed = messages.complete(claim, "回复")
        assert len(messages.external_message("owner", sent.message.message_id)) == 2
        assert messages.external_message("owner", turn_id=turn_id) == (completed,)
        (supplement,) = messages.external_message("another", extra.item.message.message_id)
        assert supplement.turn_id == turn_id and supplement.reply is None
        with pytest.raises(CoreError) as hidden:
            messages.external_message("another", turn_id=turn_id)
        assert hidden.value.code == "MESSAGE_NOT_FOUND"


async def test_rejected_model_budget_does_not_consume_extra(tmp_path):
    from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget

    class Model:
        supports_conversation = True

        def measure_input(self, inputs, tools, call_id):
            assert [m.text for m in inputs][-2:] == ["开始", "补充"]
            return ModelInputBudget(100, 1)

        async def step(self, inputs, tools):
            pytest.fail("超预算的请求不能派发")

    with open_core(tmp_path / "core.db", templates=(AgentTemplate("test"),)) as core:
        agent = core.agents.create("甲", "test").agent_id
        target = core.messages.default_target(agent)
        run = core.agents.attach_run(agent, "run")
        core.messages.accept_external("viewer", target, Submission("start", "开始"))
        extra = core.messages.accept_external(
            "viewer", target, Submission("more", "补充", purpose="supplement")
        )
        failed = await core.run_next(run, Model())
        assert failed.delivery.error == "MODEL_INPUT_TOO_LARGE"
        assert core.messages.delivery(agent, extra.item.delivery.delivery_id) == extra.item
        claim = core.messages.claim(run)
        assert claim.turn.message == extra.item.message and claim.turn.turn_id != failed.turn_id
