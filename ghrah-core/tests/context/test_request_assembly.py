"""装配注册边界和各 Agent 的请求隔离。"""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from ghrah.chat.message import ChatMessage
from ghrah.context.assembly.runtime import SNAPSHOT_HEADER, AssemblyRuntime
from ghrah.context.assembly.skill import SKILL_CATALOG
from ghrah.context.assembly.spec import (
    AssemblyContext,
    InjectionChannel,
    InjectionEvent,
    InjectionPayload,
)
from ghrah.context.window import WindowManager


def test_duplicate_provider_fails_at_registration() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        AssemblyRuntime((SKILL_CATALOG, SKILL_CATALOG))


def test_snapshot_registration_rejects_oneshot_events() -> None:
    with pytest.raises(ValueError, match="only supported for oneshot"):
        replace(SKILL_CATALOG, trigger_on=(InjectionEvent.USER_TURN_START,))


async def test_events_mark_only_registered_notices_in_target_session() -> None:
    clock_provider = AsyncMock(return_value=InjectionPayload("start time"))
    guide_provider = AsyncMock(return_value=InjectionPayload("new guide"))
    clock = replace(
        SKILL_CATALOG,
        name="clock",
        order=100,
        channel=InjectionChannel.ONESHOT,
        provider=clock_provider,
        trigger_on=(InjectionEvent.USER_TURN_START,),
    )
    guide = replace(
        clock,
        name="guide",
        order=200,
        provider=guide_provider,
        trigger_on=(InjectionEvent.TOOL_SURFACE_CHANGED,),
    )
    runtime = AssemblyRuntime((clock, guide))
    runtime.on_event("A", InjectionEvent.USER_TURN_START)
    runtime.on_event("A", InjectionEvent.USER_TURN_START)
    runtime.on_event("B", InjectionEvent.TOOL_SURFACE_CHANGED)
    clock_provider.assert_not_awaited()
    guide_provider.assert_not_awaited()

    a, b = AssemblyContext(None, session_id="A"), AssemblyContext(None, session_id="B")
    first = await runtime.assemble([], a)
    assert [message.text for message in first.messages] == ["start time"]
    assert [entry["status"] for entry in first.entries] == ["included", "idle"]
    runtime.acknowledge("A", first)
    assert (await runtime.assemble([], a)).messages == []
    second = await runtime.assemble([], b)
    assert [message.text for message in second.messages] == ["new guide"]
    clock_provider.assert_awaited_once_with(a)
    guide_provider.assert_awaited_once_with(b)

    # 只有创建 Agent 时实际登记了相应通知，事件才会排队。
    limited = AssemblyRuntime((clock,))
    limited.on_event("A", InjectionEvent.TOOL_SURFACE_CHANGED)
    assert (await limited.assemble([], a)).messages == []


async def test_snapshot_is_ordered_and_scoped_to_current_reader() -> None:
    earlier = replace(
        SKILL_CATALOG,
        name="other",
        order=100,
        provider=AsyncMock(return_value=InjectionPayload("first")),
    )
    runtime = AssemblyRuntime((SKILL_CATALOG, earlier))
    base = [ChatMessage.user("question")]
    for catalog in ("agent A", "agent B", "agent A"):
        result = await runtime.assemble(base, AssemblyContext(AsyncMock(return_value=catalog)))
        assert [m.text for m in result.messages] == [
            "question",
            f"{SNAPSHOT_HEADER}\n\nfirst\n\n{catalog}",
        ]
        assert [entry["name"] for entry in result.entries] == ["other", "skill-catalog"]
    assert len(base) == 1


async def test_oneshot_is_scoped_and_snapshot_items_are_deduplicated() -> None:
    notice = replace(
        SKILL_CATALOG,
        name="notice",
        channel=InjectionChannel.ONESHOT,
        provider=AsyncMock(
            side_effect=[InjectionPayload("updated"), InjectionPayload("next update")]
        ),
    )
    runtime = AssemblyRuntime((notice, SKILL_CATALOG, replace(SKILL_CATALOG, name="alias")))
    runtime.trigger("A", "notice")
    runtime.trigger("A", "notice")
    for session, expected in [("B", False), ("A", True), ("A", False)]:
        result = await runtime.assemble(
            [], AssemblyContext(AsyncMock(return_value="skills"), session_id=session)
        )
        assert result.messages[0].text == SNAPSHOT_HEADER + "\n\nskills"
        assert [m.text for m in result.messages[1:]] == (["updated"] if expected else [])
        runtime.acknowledge(session, result)

    runtime.trigger("A", "notice")
    ctx = AssemblyContext(AsyncMock(return_value="skills"), session_id="A")
    assert (await runtime.assemble([], ctx)).messages[-1].text == "next update"
    assert notice.provider.await_count == 2


async def test_budget_evicts_low_priority_and_keeps_unsent_notice_pending() -> None:
    important = replace(
        SKILL_CATALOG,
        name="environment",
        order=100,
        provider=AsyncMock(return_value=InjectionPayload("short update")),
    )
    low_priority = replace(
        SKILL_CATALOG, provider=AsyncMock(return_value=InjectionPayload("技" * 80))
    )
    notice = replace(
        SKILL_CATALOG,
        name="tool-guide",
        order=150,
        channel=InjectionChannel.ONESHOT,
        provider=AsyncMock(return_value=InjectionPayload("指" * 35)),
    )
    runtime = AssemblyRuntime((low_priority, notice, important))
    runtime.trigger("session", notice.name)
    ctx = AssemblyContext(None, session_id="session")
    base = [ChatMessage.user("问" * 100)]
    window = WindowManager(max_tokens=200)

    limited = await runtime.assemble(base, ctx, window=window, budget_ratio=0.25)
    assert [entry["status"] for entry in limited.entries] == ["included", "evicted", "evicted"]
    assert [entry.get("reason") for entry in limited.entries] == [None, "budget", "budget"]
    assert "short update" in limited.messages[-1].text
    assert limited.messages[0] is base[0]
    assert limited.budget["injection_limit_tokens"] == 50
    assert window.estimate_tokens(limited.messages) <= 150
    runtime.acknowledge("session", limited)

    no_room = await runtime.assemble(
        base, ctx, window=WindowManager(max_tokens=window.estimate_tokens(base))
    )
    assert no_room.messages == base
    assert all(entry["status"] == "evicted" for entry in no_room.entries)
    runtime.acknowledge("session", no_room)

    next_request = await runtime.assemble(base, ctx, window=window)
    assert next_request.entries[1]["status"] == "included"
    assert next_request.messages[-1].source == "assembly:tool-guide"
    runtime.acknowledge("session", next_request)
    assert (await runtime.assemble(base, ctx)).entries[1]["status"] == "idle"


async def test_retry_budgets_growing_snapshot_around_sent_notice() -> None:
    snapshot = replace(
        SKILL_CATALOG,
        order=100,
        provider=AsyncMock(side_effect=[InjectionPayload("old"), InjectionPayload("新" * 85)]),
    )
    notice = replace(
        SKILL_CATALOG,
        name="clock",
        order=300,
        channel=InjectionChannel.ONESHOT,
        provider=AsyncMock(return_value=InjectionPayload("start time")),
    )
    runtime = AssemblyRuntime((snapshot, notice))
    runtime.trigger("session", notice.name)
    ctx = AssemblyContext(None, session_id="session")
    base = [ChatMessage.user("问" * 40)]
    window = WindowManager(max_tokens=100)
    first = await runtime.assemble(base, ctx, window=window)
    assert [entry["status"] for entry in first.entries] == ["included", "included"]
    runtime.acknowledge("session", first)

    retry = await runtime.assemble(base, ctx, window=window, retry_from=first)
    assert retry.messages == [base[0], first.messages[-1]]
    assert retry.entries[0]["status"] == "evicted"
    notice.provider.assert_awaited_once()
    assert window.estimate_tokens(retry.messages) <= window.max_tokens


async def test_replay_after_sqlite_reopen(tmp_path) -> None:
    from ghrah.chat.factory import ChatMessageFactory
    from ghrah.context import ContextManager
    from ghrah.context.assembly.envelope import replay_request
    from ghrah.context.persistence.sqlite_backend import SqliteBackend

    path = tmp_path / "history.db"
    backend = SqliteBackend(db_path=path, run_id="original")
    await backend.connect()
    try:
        cm = ContextManager(
            agent_name="agent", persistence=backend, message_factory=ChatMessageFactory()
        )
        cm.begin_iteration()
        cm.add_messages(
            [
                ChatMessage.system("identity"),
                ChatMessage.user("steer", metadata={"delivery_id": "d1"}),
            ]
        )
        base = cm.request_history()
        # 模拟窗口改写，既要还原历史引用，也要恢复只存在于本次发送视图的文本。
        result = await AssemblyRuntime((SKILL_CATALOG,)).assemble(
            [*base, ChatMessage.system("window summary")],
            AssemblyContext(AsyncMock(return_value="skills A")),
        )
        env = result.envelope(base, [])
        assert env["persistent"] == [1]
        assert env["stable_digest"]
        cm.add_messages([ChatMessage.ai(text="response")])
        await cm.commit_iteration_async(
            ability_names=["conversation"], llm_metadata={"request_envelope": env}
        )
        await cm.persist()
    finally:
        await backend.close()
    backend = SqliteBackend(db_path=path, run_id="restored")
    await backend.connect()
    try:
        restored = ContextManager(
            agent_name="agent", persistence=backend, message_factory=ChatMessageFactory()
        )
        await restored.restore("agent")
        saved = restored.active_head.metadata["request_envelope"]
        assert replay_request(restored.get_messages(), saved) == result.messages
    finally:
        await backend.close()


def test_stable_scoped_persona_replaces_default_and_keeps_order() -> None:
    from ghrah.context.assembly.stable import StableSection, render_stable_prompt

    assert (
        render_stable_prompt(
            defaults={
                StableSection.BEHAVIOR: "report failures",
                StableSection.PERSONA_PREFIX: "default",
                StableSection.IDENTITY: "identity",
            },
            scoped={StableSection.PERSONA_PREFIX: "custom persona"},
        )
        == "identity\n\ncustom persona\n\nreport failures"
    )


def test_turn_count_uses_chain_not_the_compacted_view_or_fork_seed() -> None:
    from ghrah.chat.factory import ChatMessageFactory
    from ghrah.context import ContextManager
    from ghrah.context.manager import USER_TURN_START

    cm = ContextManager(agent_name="agent", message_factory=ChatMessageFactory())
    cm.begin_iteration()
    cm.add_messages([ChatMessage.user("first", source="human:user")])
    assert cm.current_user_turn_number() == 1
    cm.commit_iteration()
    cm.commit_compact_node([ChatMessage.system("summary")])
    assert cm.current_user_turn_number() == 1
    cm.begin_iteration()
    cm.add_messages(
        [
            ChatMessage.user(
                "follow-up injection", source="human:user", metadata={USER_TURN_START: False}
            ),
            ChatMessage.user("second", metadata={USER_TURN_START: True}),
        ]
    )
    assert cm.current_user_turn_number() == 2
    cm.commit_iteration()
    fork = cm.create_session(
        origin_session_id=cm.active_session_id, origin_node_id=cm.active_head.id
    )
    cm.activate_session(fork.session_id)
    assert cm.current_user_turn_number() == 0


async def test_turn_snapshot_sends_only_number_when_no_phase_is_known() -> None:
    from ghrah.context.assembly.spec import UserTurnContext
    from ghrah.context.assembly.turn import provide_turn_progress

    payload = await provide_turn_progress(
        AssemblyContext(None, read_user_turn_progress=lambda: UserTurnContext(2))
    )
    assert payload is not None
    assert payload.text == "Current user turn number in this session: 2."
