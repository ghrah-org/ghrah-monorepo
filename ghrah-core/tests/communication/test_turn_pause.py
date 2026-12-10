# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""通过 CorePort 验证暂停检查点、重新领取和原队列保序。"""

import asyncio
from datetime import UTC, datetime

import pytest
from test_message_sessions import agent_for
from test_turn_rollback import send, snapshot, turn_control_port

from ghrah.ability.execution.hooks import HookPoint, HookResult
from ghrah.chat.content import TextBlock, ToolCallBlock
from ghrah.chat.format import LLMResponse, LLMStreamEvent
from ghrah.chat.message import ChatMessage
from ghrah.communication import MessageManager
from ghrah.context.persistence.sqlite_backend import SqliteBackend
from ghrah.core.api.errors import CoreApiError
from ghrah.core.events import GenerationPreviewEvent
from ghrah.types.results import ActionOutcome, ActionResult

pytest_plugins = ["test_turn_rollback"]


async def test_idle_pause_does_not_write_or_block(rollback_runtime):
    _, backend, mm, port = rollback_runtime
    before = snapshot(backend.db_path)
    assert (await port.turns.pause(agent_id="agent")).status == "idle"
    assert snapshot(backend.db_path) == before
    request = await send(mm, "after idle")
    await mm.dispatch_pending()
    assert len(await mm.get_replies(request.message_id)) == 1


async def test_hard_pause_cancels_native_preview_and_resume_starts_new_generation(
    rollback_runtime, monkeypatch
):
    agent, backend, mm, port = rollback_runtime
    entered = asyncio.Event()
    previews = []
    publish = agent._event_publisher.publish

    async def observe(event):
        if isinstance(event, GenerationPreviewEvent):
            previews.append(event)
        await publish(event)

    class Model:
        calls = 0
        closed = 0

        async def stream(self, messages):
            self.calls += 1
            try:
                if self.calls == 1:
                    yield LLMStreamEvent(block=TextBlock(text="partial"))
                    entered.set()
                    await asyncio.Future()
                yield LLMStreamEvent(block=TextBlock(text="resumed answer"))
                yield LLMStreamEvent(
                    response=LLMResponse(content_blocks=[TextBlock(text="resumed answer")])
                )
            finally:
                self.closed += 1

    model = Model()
    monkeypatch.setattr(agent, "_llm", model)
    monkeypatch.setattr(agent._event_publisher, "publish", observe)
    request = await mm.send_external(
        sender="user",
        recipient_ids=("agent",),
        content="stream a reply",
        idempotency_key="stream-pause",
        metadata={"room_id": "stream-room"},
    )
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        turn_id = agent._context_manager.active_turn_id
        receipt = await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
        await asyncio.wait_for(dispatch, 3)
    finally:
        if not dispatch.done():
            dispatch.cancel()
        await asyncio.gather(dispatch, return_exceptions=True)

    assert model.closed == 1
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "paused"
    assert [event.status for event in previews] == ["open", "cancelled"]
    assert all(event.delivery_context["room_id"] == "stream-room" for event in previews)
    assert not await mm.get_replies(request.message_id)
    (delivery,) = await mm.get_deliveries(request.message_id)
    checkpoint = await backend.load_node("agent", delivery.consumed_node_id)
    assert all("partial" not in message.text for message in checkpoint.messages_delta)

    await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=receipt.pause_attempt)
    await asyncio.wait_for(mm.dispatch_pending(), 3)
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "closed"
    assert model.calls == model.closed == 2
    assert [event.status for event in previews] == ["open", "cancelled", "open", "completed"]
    assert previews[0].generation_id != previews[-1].generation_id
    (reply,) = await mm.get_replies(request.message_id)
    assert reply.content == "resumed answer"


async def test_soft_pause_reopen_resume_preserves_turn_and_queue(rollback_runtime, monkeypatch):
    agent, backend, mm, port = rollback_runtime
    cm = agent._context_manager
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    monkeypatch.setattr(agent.config, "max_iterations", 2)

    async def action(_, delivery_context=None):
        calls.append((cm.active_turn_id, agent._iteration_state.iteration))
        if len(calls) == 1:
            entered.set()
            await release.wait()
        return {"results": []}

    monkeypatch.setattr(agent, "_action", action)
    opener = await send(mm, "A")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        turn_id = cm.active_turn_id
        assert (await port.turns.pause(agent_id="agent", turn_id=turn_id)).status == "pausing"
        later = await mm.send_external(
            sender="user",
            recipient_ids=("agent",),
            content="B",
            idempotency_key="B",
            delivery_policy="inject",
            await_reply=False,
        )
        assert later.deliveries[0].delivery_policy == "queue"
        third = await send(mm, "C")
    finally:
        release.set()
        await asyncio.wait_for(dispatch, 3)
    (old,) = await mm.get_deliveries(opener.message_id)
    assert old.turn_id == turn_id and old.attempts == 1 and old.consumed_node_id
    assert len(calls) == 1 and cm.active_turn_id is None
    assert not await mm.get_replies(opener.message_id)
    view = await port.turns.get(agent_id="agent", turn_id=turn_id)
    assert view.status == "paused"
    assert (await port.turns.list(agent_id="agent", status="paused")).items == [view]
    queue = await port.deliveries.queue(agent_id="agent", session_id=cm.active_session_id)
    assert [item.display_state for item in queue.entries] == ["paused", "queued", "queued"]
    assert queue.entries[1].queue_reason == "turn_paused"
    assert queue.entries[1].blocked_by_delivery_id == old.delivery_id

    scheduled = await mm.schedule_task(agent_id="agent", run_at=datetime.now(UTC), content="D")
    await asyncio.wait_for(mm.dispatch_pending(), 3)
    (run,) = await mm.list_scheduled_runs(scheduled.task_id)
    (other,) = await mm.get_deliveries(run.message_id)
    assert other.state.value == "completed" and other.turn_id != turn_id
    assert calls[1:3] == [(other.turn_id, 0), (other.turn_id, 1)]
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "paused"

    await mm.close()
    async with SqliteBackend(backend.db_path) as reopened:
        fresh, _ = await agent_for(reopened, "agent", [], restore=True)
        fresh_cm = fresh._context_manager
        monkeypatch.setattr(fresh.config, "max_iterations", 3)

        async def resumed_action(_, delivery_context=None):
            calls.append((fresh_cm.active_turn_id, fresh._iteration_state.iteration))
            return {"results": []}

        monkeypatch.setattr(fresh, "_action", resumed_action)
        fresh_mm = MessageManager(
            backend.db_path,
            adopt_legacy_chain=True,
            project_id="p",
            agent_ids=("agent",),
            session_routing=True,
        )
        await fresh_mm.open(start_dispatcher=False)
        try:
            async with turn_control_port(fresh, reopened, fresh_mm) as fresh_port:
                assert (
                    await fresh_port.turns.get(agent_id="agent", turn_id=turn_id)
                ).status == "paused"
                resumed = await asyncio.gather(
                    *[
                        fresh_port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=1)
                        for _ in range(2)
                    ]
                )
                assert all(
                    item.status == "resume_queued" and item.delivery_id == old.delivery_id
                    for item in resumed
                )
                await asyncio.wait_for(fresh_mm.dispatch_pending(), 3)
                assert (
                    await fresh_port.turns.get(agent_id="agent", turn_id=turn_id)
                ).status == "closed"
            (finished,) = await fresh_mm.get_deliveries(opener.message_id)
            (second,) = await fresh_mm.get_deliveries(later.message_id)
            (last,) = await fresh_mm.get_deliveries(third.message_id)
            assert len(await fresh_mm.get_replies(opener.message_id)) == 1
            turns = await reopened.list_turns("agent", fresh_cm.active_session_id, None, 10)
            assert len(turns) == 4
        finally:
            await fresh_mm.close()

    assert finished.delivery_id == old.delivery_id and finished.turn_id == turn_id
    assert finished.attempts == 2 and finished.consumed_node_id == old.consumed_node_id
    assert [step for key, step in calls if key == turn_id] == [0, 1]
    assert calls[3] == (turn_id, 1)
    assert [key for key, step in calls if step == 0] == [
        turn_id,
        other.turn_id,
        second.turn_id,
        last.turn_id,
    ]


@pytest.mark.parametrize("pause_during", ["action", "max_iterations_hook", "closing_ability"])
async def test_soft_pause_preserves_iteration_limit_finalization(
    rollback_runtime, monkeypatch, pause_during
):
    agent, _, mm, port = rollback_runtime
    cm = agent._context_manager
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    monkeypatch.setattr(agent.config, "max_iterations", 1)

    async def action(_, delivery_context=None):
        calls.append("action")
        if pause_during == "action":
            entered.set()
            await release.wait()
        return {"results": []}

    async def hooks(point, *_):
        if point == HookPoint.ON_MAX_ITERATIONS:
            calls.append("max_iterations_hook")
            if pause_during == "max_iterations_hook":
                entered.set()
                await release.wait()
            return HookResult.route("conversation")

    async def closing_ability(*_):
        calls.append("closing_ability")
        if pause_during == "closing_ability":
            entered.set()
            await release.wait()
        return ActionResult(outcome=ActionOutcome.SUCCESS, data={"response": "finalized"})

    monkeypatch.setattr(agent, "_action", action)
    monkeypatch.setattr(agent, "_run_hooks", hooks)
    monkeypatch.setattr(agent._ability_executor, "execute_ability", closing_ability)
    opener = await send(mm, "last iteration")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        turn_id = cm.active_turn_id
        receipt = await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="soft")
        assert receipt.status == "pausing"
    finally:
        release.set()
        await asyncio.wait_for(dispatch, 3)

    paused = await port.turns.get(agent_id="agent", turn_id=turn_id)
    assert paused.status == "paused"
    expected_calls = ["action", "max_iterations_hook", "closing_ability"]
    assert calls == expected_calls[: expected_calls.index(pause_during) + 1]
    assert not await mm.get_replies(opener.message_id)

    await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=receipt.pause_attempt)
    await asyncio.wait_for(mm.dispatch_pending(), 3)
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "closed"
    assert calls == expected_calls
    (reply,) = await mm.get_replies(opener.message_id)
    assert reply.content == "finalized"


async def test_hard_pause_does_not_replay_cancelled_closing_ability(rollback_runtime, monkeypatch):
    agent, backend, mm, port = rollback_runtime
    cm = agent._context_manager
    entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    monkeypatch.setattr(agent.config, "max_iterations", 1)
    result = ActionResult(outcome=ActionOutcome.SUCCESS, data={"response": "committed"})

    async def action(_, delivery_context=None):
        calls.append("action")
        return {"results": [{"ability_name": "conversation", "action_result": result}]}

    async def hooks(point, *_):
        if point == HookPoint.ON_MAX_ITERATIONS:
            calls.append("max_iterations_hook")
            return HookResult.route("conversation")

    async def closing_ability(*_):
        calls.append("closing_ability")
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return ActionResult(outcome=ActionOutcome.SUCCESS, data={"response": "replayed"})

    monkeypatch.setattr(agent, "_action", action)
    monkeypatch.setattr(agent, "_run_hooks", hooks)
    monkeypatch.setattr(agent._ability_executor, "execute_ability", closing_ability)
    opener = await send(mm, "cancelled finalization")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        turn_id = cm.active_turn_id
        receipt = await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
        assert receipt.status == "pausing"
    finally:
        release.set()
        await asyncio.wait_for(dispatch, 3)

    assert cancelled.is_set()
    paused = await port.turns.get(agent_id="agent", turn_id=turn_id)
    assert paused.status == "paused"
    (delivery,) = await mm.get_deliveries(opener.message_id)
    checkpoint = await backend.load_node("agent", delivery.last_node_id)
    assert checkpoint.parent_id == delivery.consumed_node_id
    assert checkpoint.metadata["node_kind"] == "turn_pause"
    assert checkpoint.metadata["effect_evidence"] == "unknown"
    assert not await mm.get_replies(opener.message_id)

    await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=receipt.pause_attempt)
    await asyncio.wait_for(mm.dispatch_pending(), 3)
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "closed"
    assert calls == ["action", "max_iterations_hook", "closing_ability"]
    (reply,) = await mm.get_replies(opener.message_id)
    assert reply.content == "committed"


async def test_hard_pause_keeps_input_rolls_back_state_and_closes_tool_call(
    rollback_runtime,
    monkeypatch,
):
    agent, backend, mm, port = rollback_runtime
    cm = agent._context_manager
    base = cm.active_head
    entered, cancelled = asyncio.Event(), asyncio.Event()
    calls = 0
    monkeypatch.setattr(agent.config, "max_iterations", 1)

    async def action(_, delivery_context=None):
        nonlocal calls
        calls += 1
        if calls == 1:
            cm.add_messages(
                [ChatMessage.ai([ToolCallBlock(id="tool", name="effect", arguments={})])]
            )
            cm.apply_state_changes({"external_effect": True})
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return {"results": []}

    monkeypatch.setattr(agent, "_action", action)
    request = await send(mm, "input")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    await asyncio.wait_for(entered.wait(), 3)
    turn_id = cm.active_turn_id
    soft = await port.turns.pause(agent_id="agent", turn_id=turn_id)
    hard = await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
    assert (soft.mode, hard.mode) == ("soft", "hard")
    await asyncio.wait_for(dispatch, 3)
    assert cancelled.is_set()
    (delivery,) = await mm.get_deliveries(request.message_id)
    node = await backend.load_node("agent", delivery.consumed_node_id)
    assert node.parent_id == base.id and node.agent_state == base.agent_state
    assert node.metadata["node_kind"] == "turn_pause"
    assert node.metadata["effect_evidence"] == "unknown"
    assert [message.role for message in node.messages_delta] == ["user", "ai", "tool"]
    assert node.messages_delta[-1].tool_results[0].tool_call_id == "tool"
    assert not await mm.get_replies(request.message_id)
    with pytest.raises(CoreApiError, match="turn_execution_changed"):
        await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=2)
    await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=1)
    await asyncio.wait_for(mm.dispatch_pending(), 3)
    assert calls == 2
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "closed"


async def test_explicit_abort_releases_paused_opener(rollback_runtime, monkeypatch):
    agent, _, mm, port = rollback_runtime
    entered = asyncio.Event()
    original = agent._action

    async def action(data, delivery_context=None):
        entered.set()
        await asyncio.Future()
        return await original(data, delivery_context)

    monkeypatch.setattr(agent, "_action", action)
    request = await send(mm, "A")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    await asyncio.wait_for(entered.wait(), 3)
    turn_id = agent._context_manager.active_turn_id
    await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
    await asyncio.wait_for(dispatch, 3)
    later = await send(mm, "B")
    await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=1)
    aborted = await port.turns.abort(agent_id="agent", turn_id=turn_id)
    assert aborted.aborted
    monkeypatch.setattr(agent, "_action", original)
    await mm.dispatch_pending()
    assert not await mm.get_replies(request.message_id)
    assert len(await mm.get_replies(later.message_id)) == 1


async def test_pause_before_first_input_consumption(rollback_runtime, monkeypatch):
    agent, _, mm, port = rollback_runtime
    entered, release = asyncio.Event(), asyncio.Event()
    receive = agent.receive_atomic

    async def wait_before_entry(message, *args, **kwargs):
        entered.set()
        await release.wait()
        return await receive(message, *args, **kwargs)

    monkeypatch.setattr(agent, "receive_atomic", wait_before_entry)
    request = await send(mm, "input")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        (claimed,) = await mm.get_deliveries(request.message_id)
        await port.turns.pause(agent_id="agent", turn_id=claimed.turn_id)
    finally:
        release.set()
        await asyncio.wait_for(dispatch, 3)
    (paused,) = await mm.get_deliveries(request.message_id)
    assert paused.consumed_node_id is None
    assert (await port.turns.get(agent_id="agent", turn_id=claimed.turn_id)).status == "paused"
    await port.turns.resume(agent_id="agent", turn_id=claimed.turn_id, pause_attempt=1)
    await mm.dispatch_pending()
    (resumed,) = await mm.get_deliveries(request.message_id)
    assert resumed.turn_id == claimed.turn_id and resumed.delivery_id == claimed.delivery_id
    assert resumed.attempts == 2 and resumed.consumed_node_id
    assert len(await mm.get_replies(request.message_id)) == 1


async def test_failed_suspend_rolls_back_checkpoint_and_input(rollback_runtime, monkeypatch):
    agent, backend, mm, port = rollback_runtime
    cm = agent._context_manager
    parent = cm.active_head.id
    entered = asyncio.Event()

    async def action(_, delivery_context=None):
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(agent, "_action", action)
    async with mm._sqlite.transaction() as db:
        await db.execute(
            "CREATE TRIGGER reject_pause BEFORE UPDATE OF state ON mm_deliveries "
            "WHEN NEW.state='pending' AND OLD.state='processing' "
            "BEGIN SELECT RAISE(ABORT, 'pause transaction failed'); END"
        )
    request = await send(mm, "input")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    await asyncio.wait_for(entered.wait(), 3)
    turn_id = cm.active_turn_id
    await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
    await asyncio.wait_for(dispatch, 3)
    await cm.restore("agent")
    (delivery,) = await mm.get_deliveries(request.message_id)
    assert delivery.consumed_node_id is None and delivery.last_node_id is None
    assert cm.active_head.id == parent
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status != "paused"
    assert not await mm.get_replies(request.message_id)
    assert (await backend.load_turn("agent", turn_id))["status"] == "failed"


async def test_hard_pause_keeps_in_progress_commit(rollback_runtime, monkeypatch):
    agent, backend, mm, port = rollback_runtime
    cm = agent._context_manager
    commit = mm._sqlite.commit_iteration
    entered, release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(agent.config, "max_iterations", 2)

    async def hold_commit(*args, **kwargs):
        entered.set()
        await release.wait()
        return await commit(*args, **kwargs)

    async def action(_, delivery_context=None):
        cm.apply_state_changes({"won": True})
        return {"results": []}

    monkeypatch.setattr(agent, "_action", action)
    monkeypatch.setattr(mm._sqlite, "commit_iteration", hold_commit)
    request = await send(mm, "A")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        turn_id = cm.active_turn_id
        paused = await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
        assert paused.status == "pausing"
        assert (
            await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=1)
        ).status == "pausing"
    finally:
        release.set()
        await asyncio.wait_for(dispatch, 3)
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "paused"
    (delivery,) = await mm.get_deliveries(request.message_id)
    node = await backend.load_node("agent", delivery.consumed_node_id)
    assert node.id == cm.active_head.id
    assert node.metadata.get("node_kind") != "turn_pause"
    assert node.agent_state["won"] is True
    assert not await mm.get_replies(request.message_id)


@pytest.mark.parametrize("mode", ["soft", "hard"])
async def test_pause_while_waiting_for_approval(rollback_runtime, monkeypatch, mode):
    agent, _, mm, port = rollback_runtime
    cm = agent._context_manager
    waiting, release = asyncio.Event(), asyncio.Event()

    async def action(_, delivery_context=None):
        await cm.open_hitl_request(
            promise_id="approval",
            ability_name="tool",
            tool_call_id="call",
            tool_call={},
            reason="approval",
            options={},
            deadline_at=None,
        )
        waiting.set()
        await release.wait()
        return {"results": []}

    monkeypatch.setattr(agent, "_action", action)
    await send(mm, "approval")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    try:
        await asyncio.wait_for(waiting.wait(), 3)
        turn_id = cm.active_turn_id
        assert (await port.turns.pause(agent_id="agent", turn_id=turn_id, mode=mode)).status == (
            "pausing"
        )
        if mode == "soft":
            assert (
                await port.hitl.get(agent_id="agent", promise_id="approval")
            ).status == "pending"
            await cm.resolve_hitl_request(
                "approval", approved=True, resolved_by="user", resolution={}
            )
    finally:
        if mode == "soft":
            release.set()
        await asyncio.wait_for(dispatch, 3)
    assert (await port.turns.get(agent_id="agent", turn_id=turn_id)).status == "paused"
    assert (await port.hitl.get(agent_id="agent", promise_id="approval")).status == (
        "cancelled" if mode == "hard" else "approved"
    )


@pytest.mark.parametrize("change", ["branch_head", "branch_archived"])
async def test_resume_rejects_changed_branch(rollback_runtime, monkeypatch, change):
    agent, backend, mm, port = rollback_runtime
    cm = agent._context_manager
    parent = cm.active_head.id
    branch_id = cm.get_active_session_branch().branch_id
    entered = asyncio.Event()

    async def action(_, delivery_context=None):
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(agent, "_action", action)
    await send(mm, "A")
    dispatch = asyncio.create_task(mm.dispatch_pending())
    await asyncio.wait_for(entered.wait(), 3)
    turn_id = cm.active_turn_id
    await port.turns.pause(agent_id="agent", turn_id=turn_id, mode="hard")
    await asyncio.wait_for(dispatch, 3)
    async with mm._sqlite.transaction() as db:
        if change == "branch_head":
            await db.execute(
                "UPDATE branches SET head_node_id=? WHERE branch_id=?", (parent, branch_id)
            )
        else:
            await db.execute(
                "UPDATE branches SET lifecycle='archived' WHERE branch_id=?", (branch_id,)
            )
    state = snapshot(backend.db_path)
    reason = "session_head_changed" if change == "branch_head" else "session_or_branch_closed"
    with pytest.raises(CoreApiError, match=reason):
        await port.turns.resume(agent_id="agent", turn_id=turn_id, pause_attempt=1)
    assert snapshot(backend.db_path) == state
