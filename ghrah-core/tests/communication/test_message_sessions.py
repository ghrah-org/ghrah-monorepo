# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受理时固定 Session、迟到回复和关闭会话隔离测试。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import aiosqlite
import pytest
from _helpers import ScriptedLLM

from ghrah.ability.builtin.core.operations.conversation import ConversationAbility
from ghrah.agents.builder import AgentBuilder
from ghrah.communication import DeliveryState, MessageKind, MessageManager
from ghrah.context.persistence.sqlite_backend import SqliteBackend
from ghrah.core.config import AgentConfig
from ghrah.types.config_types import ContextConfig


async def agent_for(backend, agent_id, replies, *, restore=False, auto_persist=False):
    llm = ScriptedLLM(replies)
    agent = AgentBuilder.from_config(
        AgentConfig(
            name=agent_id, agent_id=agent_id, context=ContextConfig(auto_persist=auto_persist)
        ),
        abilities=[ConversationAbility()],
        llm_factory=lambda config: llm,
        persistence_factory=lambda config: backend,
    )
    if restore:
        await agent._context_manager.restore(agent_id)
    else:
        await agent._context_manager.persist()
    return agent, llm


def manager_for(path):
    return MessageManager(path, project_id="p", agent_ids=("a", "b"), session_routing=True)


async def test_scheduled_task_reopens_from_fixed_history_and_forks_each_run(tmp_path, monkeypatch):
    from ghrah.chat.message import ChatMessage

    path = tmp_path / "scheduled.sqlite"
    now = datetime(2026, 12, 1, 1, 0, tzinfo=UTC).timestamp()
    monkeypatch.setattr(
        "ghrah.communication.message_manager.time", SimpleNamespace(time=lambda: now)
    )
    first_due = datetime.fromtimestamp(now, UTC) + timedelta(seconds=60)
    async with SqliteBackend(path) as backend:
        agent, _ = await agent_for(backend, "a", [])
        cm = agent._context_manager
        session_id = cm.active_session_id
        parent_branch_id = cm.get_active_session_branch().branch_id
        cm.begin_iteration()
        cm.add_messages([ChatMessage.user("original plan"), ChatMessage.ai(text="plan saved")])
        anchor = cm.commit_iteration()
        await cm.persist()
        async with manager_for(path) as manager:
            task = await manager.schedule_task(
                agent_id="a",
                run_at=first_due,
                content="run the scheduled check",
                interval_seconds=60,
            )
            assert task.anchor_branch_id == parent_branch_id
            assert task.anchor_node_id == anchor.id
            await manager.dispatch_pending()
            assert await manager.list_scheduled_runs(task.task_id) == ()
            cm.begin_iteration()
            cm.add_messages([ChatMessage.user("later unrelated chat")])
            latest = cm.commit_iteration()
            await cm.persist()
            later_session = await agent.create_session(name="other session")
            await agent.activate_session(later_session.session_id)
            await cm.persist()

    now = first_due.timestamp()
    async with SqliteBackend(path) as backend:
        agent, model = await agent_for(
            backend, "a", ["first result", "second result"], restore=True
        )
        cm = agent._context_manager
        async with manager_for(path) as manager:
            await manager.bind_atomic(agent)
            # Dispatcher must wake the idle Agent without an incoming human message.
            async with asyncio.timeout(3):
                while True:
                    runs = await manager.list_scheduled_runs(task.task_id)
                    if runs:
                        (delivery,) = await manager.get_deliveries(runs[0].message_id)
                        if delivery.state == DeliveryState.COMPLETED:
                            break
                    await asyncio.sleep(0.01)
            await manager.dispatch_pending()
            (first,) = await manager.list_scheduled_runs(task.task_id)
            assert first.scheduled_at == first_due
            assert len(model.calls) == 1
            assert [msg.text for msg in model.calls[0] if msg.role != "system"] == [
                "original plan",
                "plan saved",
                "run the scheduled check",
            ]
            assert model.calls[0][-1].source == f"scheduler:{task.task_id}"
            assert cm.active_session_id == later_session.session_id
            assert cm.get_branch_head(session_id, parent_branch_id).id == latest.id
            assert cm.get_branch_head(session_id, first.branch_id).parent_id == anchor.id

            now += 60
            await manager.dispatch_pending()
            first, second = await manager.list_scheduled_runs(task.task_id)
            assert first.branch_id != second.branch_id
            assert second.anchor_node_id == first.anchor_node_id == anchor.id
            assert [message.text for message in model.calls[1]] == [
                message.text for message in model.calls[0]
            ]
            assert cm.get_branch_head(session_id, second.branch_id).parent_id == anchor.id
            assert cm.active_session_id == later_session.session_id
            async with aiosqlite.connect(path) as db:
                cursor = await db.execute(
                    "SELECT active_branch_id FROM sessions WHERE session_id=?", (session_id,)
                )
                assert await cursor.fetchone() == (parent_branch_id,)
                cursor = await db.execute(
                    "SELECT active_session_id FROM chain_meta WHERE agent_name='a'"
                )
                assert await cursor.fetchone() == (later_session.session_id,)


async def test_failed_scheduled_branch_does_not_block_main_chat(tmp_path):
    path = tmp_path / "scheduled-failure.sqlite"
    async with SqliteBackend(path) as backend:
        agent, model = await agent_for(backend, "a", ["normal chat finished"], auto_persist=True)
        cm = agent._context_manager
        source_head = cm.active_head.id
        source_branch = cm.get_active_session_branch().branch_id
        normal_generate = model.generate

        async def generate(messages, tools=None):
            if messages[-1].text == "scheduled failure":
                raise RuntimeError("scheduled model call failed")
            return await normal_generate(messages, tools)

        model.generate = generate
        async with manager_for(path) as manager:
            await manager.bind_atomic(agent)
            task = await manager.schedule_task(
                agent_id="a", run_at=datetime.now(UTC), content="scheduled failure"
            )
            await manager.dispatch_pending()
            (run,) = await manager.list_scheduled_runs(task.task_id)
            (failed,) = await manager.get_deliveries(run.message_id)
            assert failed.state == DeliveryState.FAILED
            assert cm.active_head.id == source_head
            assert cm.get_active_session_branch().branch_id == source_branch

            normal = await manager.send_external(
                sender="user",
                recipient_ids=("a",),
                content="continue the original chat",
                idempotency_key="normal-chat",
            )
            (pending,) = await manager.get_deliveries(normal.message_id)
            assert await manager.get_queue_blocker(pending.delivery_id) is None
            await manager.dispatch_pending()
            (finished,) = await manager.get_deliveries(normal.message_id)
            assert finished.state == DeliveryState.COMPLETED
            assert cm.active_head.parent_id == source_head
            assert cm.get_active_session_branch().branch_id == source_branch
            assert [m.text for m in model.calls[0] if m.role == "user"] == [
                "continue the original chat"
            ]


@pytest.mark.parametrize("legacy_pending_reply", [False, True])
async def test_scheduled_agent_reply_returns_to_its_branch(tmp_path, legacy_pending_reply):
    path = tmp_path / "scheduled-reply.sqlite"
    async with SqliteBackend(path) as backend:
        a, model_a = await agent_for(backend, "a", ["task sent", "reply consumed"])
        b, _ = await agent_for(backend, "b", ["reply from B"])
        cm = a._context_manager
        main_branch = cm.get_active_session_branch().branch_id
        main_head = cm.active_head.id
        original_generate = model_a.generate
        request_id = None

        async with manager_for(path) as manager:

            async def generate(messages, tools=None):
                nonlocal request_id
                if messages[-1].text == "ask B":
                    draft = await manager.prepare_send(
                        recipient_ids=("b",),
                        kind=MessageKind.REQUEST,
                        content="return a result",
                        idempotency_key="scheduled-request",
                    )
                    request_id = draft.message_id
                return await original_generate(messages, tools)

            model_a.generate = generate
            await manager.bind_atomic(a)
            task = await manager.schedule_task(
                agent_id="a", run_at=datetime.now(UTC), content="ask B"
            )
            await manager.dispatch_pending()
            (run,) = await manager.list_scheduled_runs(task.task_id)
            assert request_id is not None
            if legacy_pending_reply:
                await manager.unbind("a")
                await manager.bind_atomic(b)
                await manager.dispatch_pending()
                (reply,) = await manager.get_replies(request_id)
                (queued,) = await manager.get_deliveries(reply.message_id)
                assert queued.state == DeliveryState.PENDING

        if legacy_pending_reply:
            # 模拟修复之前已经入队、还没有 branch 路由列的数据库。
            async with aiosqlite.connect(path) as db:
                await db.execute("ALTER TABLE mm_deliveries DROP COLUMN target_branch_id")
                await db.commit()

        async with manager_for(path) as manager:
            await manager.bind_atomic(a)
            await manager.bind_atomic(b)
            await manager.dispatch_pending()
            (reply,) = await manager.get_replies(request_id)
            (finished,) = await manager.get_deliveries(reply.message_id)
            assert finished.state == DeliveryState.COMPLETED
            assert finished.target_branch_id == run.branch_id
            assert finished.result_node_id == cm.get_branch_head(run.session_id, run.branch_id).id
            assert "reply from B" in [message.text for message in model_a.calls[1]]
            assert "ask B" in [message.text for message in model_a.calls[1]]
            assert cm.get_active_session_branch().branch_id == main_branch
            assert cm.active_head.id == main_head
            assert "reply from B" not in [message.text for message in cm.get_messages()]


async def test_archived_source_session_produces_no_scheduled_deliveries(tmp_path, monkeypatch):
    now = datetime(2026, 12, 1, 1, 0, tzinfo=UTC).timestamp()
    monkeypatch.setattr(
        "ghrah.communication.message_manager.time", SimpleNamespace(time=lambda: now)
    )
    path = tmp_path / "scheduled-archived.sqlite"
    async with SqliteBackend(path) as backend:
        agent, model = await agent_for(backend, "a", [])
        cm = agent._context_manager
        source_session = cm.active_session_id
        async with manager_for(path) as manager:
            await manager.bind_atomic(agent)
            due = datetime.fromtimestamp(now + 60, UTC)
            task = await manager.schedule_task(
                agent_id="a", run_at=due, content="repeat", interval_seconds=60
            )
            once = await manager.schedule_task(agent_id="a", run_at=due, content="run once")
            other = await agent.create_session(name="new session")
            await agent.activate_session(other.session_id)
            await agent.archive_session(source_session)
            await cm.persist()

            for _ in range(3):
                now += 60
                await manager.dispatch_pending()
            assert await manager.list_scheduled_runs(task.task_id) == ()
            assert await manager.list_scheduled_runs(once.task_id) == ()
            assert model.calls == []


async def test_acceptance_freezes_sessions_and_late_reply_preserves_active_selection(tmp_path):
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        a, a_llm = await agent_for(backend, "a", ["received"])
        b, b_llm = await agent_for(backend, "b", ["done"])
        a1 = a._context_manager.active_session_id
        b1 = b._context_manager.active_session_id
        async with manager_for(path) as mm:
            request = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="old task",
                kind=MessageKind.REQUEST,
                idempotency_key="request",
            )
            assert request.sender_session_id == a1
            assert (await mm.get_deliveries(request.message_id))[0].target_session_id == b1
            a2 = await a.create_session(name="new task")
            b2 = await b.create_session(name="new task")
            await a.activate_session(a2.session_id)
            await b.activate_session(b2.session_id)
            await a._context_manager.persist()
            await b._context_manager.persist()
            # 默认会话已经变了，重复受理仍返回原消息，不重新解析默认值。
            assert (
                await mm.send(
                    sender_id="a",
                    recipient_ids=("b",),
                    content="old task",
                    kind=MessageKind.REQUEST,
                    idempotency_key="request",
                )
                == request
            )
            await mm.bind_atomic(b)
            await mm.bind_atomic(a)
            await mm.dispatch_pending()
            assert a._context_manager.active_session_id == a2.session_id
            assert b._context_manager.active_session_id == b2.session_id
            (reply,) = await mm.get_replies(request.message_id)
            assert reply.sender_session_id == b1
            assert (await mm.get_deliveries(reply.message_id))[0].target_session_id == a1
            assert a_llm.calls[0][-1].metadata["target_session_id"] == a1
            assert b_llm.calls[0][-1].metadata["target_session_id"] == b1
            assert len(a._context_manager.get_history(session_id=a2.session_id)) == 1
            assert len(b._context_manager.get_history(session_id=b2.session_id)) == 1
            async with aiosqlite.connect(path) as db:
                pointers = dict(
                    await (
                        await db.execute("SELECT agent_name, active_session_id FROM chain_meta")
                    ).fetchall()
                )
            assert pointers == {"a": a2.session_id, "b": b2.session_id}
            with pytest.raises(ValueError, match="conflicts"):
                await mm.send(
                    sender_id="a",
                    recipient_ids=("b",),
                    content="old task",
                    kind=MessageKind.REQUEST,
                    idempotency_key="request",
                    sender_session_id=a2.session_id,
                )


async def test_offline_delivery_keeps_session_after_reopen(tmp_path):
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        await agent_for(backend, "a", [])
        b, _ = await agent_for(backend, "b", [])
        b1 = b._context_manager.active_session_id
        async with manager_for(path) as mm:
            request = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="offline",
                kind=MessageKind.NOTIFICATION,
                idempotency_key="offline",
            )
            b2 = await b.create_session(name="another")
            await b.activate_session(b2.session_id)
            await b._context_manager.persist()
    async with SqliteBackend(path) as backend:
        b, llm = await agent_for(backend, "b", ["done"], restore=True)
        async with manager_for(path) as mm:
            await mm.bind_atomic(b)
            await mm.dispatch_pending()
            (delivery,) = await mm.get_deliveries(request.message_id)
            assert delivery.state == DeliveryState.COMPLETED
            assert delivery.target_session_id == delivery.consumed_session_id == b1
            assert b._context_manager.active_session_id == b2.session_id
            assert llm.calls[0][-1].text == "offline"


async def test_closed_session_blocks_only_its_own_queue(tmp_path):
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        await agent_for(backend, "a", [])
        b, llm = await agent_for(backend, "b", ["new task done"])
        b1 = b._context_manager.active_session_id
        async with manager_for(path) as mm:
            first = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="closed task",
                kind=MessageKind.NOTIFICATION,
                idempotency_key="first",
            )
            b2 = await b.create_session(name="open task")
            await b.activate_session(b2.session_id)
            await b.archive_session(b1)
            await b._context_manager.persist()
            second = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="open task",
                kind=MessageKind.NOTIFICATION,
                idempotency_key="second",
            )
            await mm.bind_atomic(b)
            await mm.dispatch_pending()
            (blocked,) = await mm.get_deliveries(first.message_id)
            assert blocked.state == DeliveryState.BLOCKED
            assert blocked.blocked_reason == "target_session_unavailable"
            assert blocked.target_session_id == b1
            assert blocked.attempts == 0
            assert (await mm.get_deliveries(second.message_id))[0].state == DeliveryState.COMPLETED
            assert len(llm.calls) == 1
            assert llm.calls[0][-1].text == "open task"
            with pytest.raises(ValueError, match="not open"):
                await mm.resume_delivery(blocked.delivery_id)
            with pytest.raises(ValueError, match="not open"):
                await mm.send(
                    sender_id="a",
                    recipient_ids=("b",),
                    content="wrong owner",
                    kind=MessageKind.NOTIFICATION,
                    idempotency_key="wrong",
                    target_sessions={"b": second.sender_session_id},
                )


async def test_reply_to_closed_request_session_is_saved_and_blocked(tmp_path):
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        a, llm = await agent_for(backend, "a", [])
        b, _ = await agent_for(backend, "b", ["done"])
        a1 = a._context_manager.active_session_id
        async with manager_for(path) as mm:
            request = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="old task",
                kind=MessageKind.REQUEST,
                idempotency_key="request",
            )
            a2 = await a.create_session(name="new task")
            await a.activate_session(a2.session_id)
            await a.archive_session(a1)
            await a._context_manager.persist()
            await mm.bind_atomic(a)
            await mm.bind_atomic(b)
            await mm.dispatch_pending()
            assert (await mm.get_deliveries(request.message_id))[0].state == DeliveryState.COMPLETED
            (reply,) = await mm.get_replies(request.message_id)
            (delivery,) = await mm.get_deliveries(reply.message_id)
            assert delivery.target_session_id == a1
            assert delivery.state == DeliveryState.BLOCKED
            assert llm.calls == []
            assert a._context_manager.active_session_id == a2.session_id


async def test_prepared_outbound_records_actual_execution_session(tmp_path):
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        a, _ = await agent_for(backend, "a", [])
        b, llm = await agent_for(backend, "b", ["done"])
        a1 = a._context_manager.active_session_id
        b1 = b._context_manager.active_session_id
        async with manager_for(path) as mm:
            request = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="input",
                kind=MessageKind.REQUEST,
                idempotency_key="request",
            )
            b2 = await b.create_session(name="other")
            await b.activate_session(b2.session_id)
            await b._context_manager.persist()
            generate = llm.generate
            drafts = []

            async def prepare(messages, tools=None):
                drafts.append(
                    await mm.prepare_send(
                        recipient_ids=("a",),
                        content="outbound",
                        kind=MessageKind.NOTIFICATION,
                        idempotency_key="outbound",
                        target_sessions={"a": a1},
                    )
                )
                return await generate(messages, tools)

            llm.generate = prepare
            await mm.bind_atomic(b)
            await mm.dispatch_pending()
            outgoing = await mm.get_message(drafts[0].message_id)
            assert (
                outgoing.origin_node_id
                == (await mm.get_deliveries(request.message_id))[0].consumed_node_id
            )
            assert outgoing.sender_session_id == b1
            (delivery,) = await mm.get_deliveries(outgoing.message_id)
            assert delivery.target_session_id == a1
            assert b._context_manager.active_session_id == b2.session_id


async def test_legacy_unscoped_message_is_not_guessed_in_strict_mode(tmp_path):
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        await agent_for(backend, "a", [])
        b, llm = await agent_for(backend, "b", [])
        async with MessageManager(path, project_id="p", agent_ids=("a", "b")) as mm:
            request = await mm.send(
                sender_id="a",
                recipient_ids=("b",),
                content="legacy",
                kind=MessageKind.REQUEST,
                idempotency_key="legacy",
            )
        async with manager_for(path) as mm:
            await mm.bind_atomic(b)
            await mm.dispatch_pending()
            (delivery,) = await mm.get_deliveries(request.message_id)
            assert delivery.state == DeliveryState.BLOCKED
            assert delivery.blocked_reason == "legacy_session_unassigned"
            assert delivery.target_session_id is None
            assert llm.calls == []
            assert await mm.get_replies(request.message_id) == ()


async def test_failed_old_session_is_diagnosed_without_blocking_new_session(tmp_path):
    """旧会话失败可诊断，新会话请求独立执行且旧队列原样保留。"""
    path = tmp_path / "core.sqlite"
    async with SqliteBackend(path) as backend:
        b, _ = await agent_for(backend, "b", ["new-session reply"])
        async with manager_for(path) as mm:
            await mm.bind_atomic(b)
            failed = await mm.send_external(
                sender="user",
                recipient_ids=("b",),
                content="old command",
                idempotency_key="old-command",
                metadata={
                    "execute_ability": {
                        "name": "send_message",
                        "args": {},
                        "call_id": "missing-tool",
                    }
                },
            )
            await mm.dispatch_pending()
            failed_delivery = (await mm.get_deliveries(failed.message_id))[0]
            assert failed_delivery.state == DeliveryState.FAILED
            queued = await mm.send_external(
                sender="user",
                recipient_ids=("b",),
                content="old queued input",
                idempotency_key="old-queued",
            )
            with pytest.raises(RuntimeError, match="message_queue_blocked"):
                await mm.wait_replies(queued.message_id, timeout=1)
            session = await b.create_session(name="new test session")
            await b.activate_session(session.session_id)
            await b._context_manager.persist()
            fresh = await mm.send_external(
                sender="user",
                recipient_ids=("b",),
                content="fresh input",
                idempotency_key="fresh",
            )
            replies = await mm.wait_replies(fresh.message_id, timeout=2)
            assert replies[0].content == "new-session reply"
            old_pending = (await mm.get_deliveries(queued.message_id))[0]
            assert (old_pending.state, old_pending.attempts) == (DeliveryState.PENDING, 0)
            assert await mm.get_queue_blocker(old_pending.delivery_id) == failed_delivery
            assert (await mm.get_deliveries(fresh.message_id))[
                0
            ].target_session_id == session.session_id
