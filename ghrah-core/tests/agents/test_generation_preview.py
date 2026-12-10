# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""模型流只投影预览；提交与取消仍以终态响应为准。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ghrah.ability.execution.base import Ability
from ghrah.ability.execution.execution_services import ExecutionServices
from ghrah.ability.execution.hooks import Hook, HookPoint, HookResult
from ghrah.ability.execution.invocation import OperationCall
from ghrah.chat.content import ReasoningBlock, TextBlock, ToolCallBlock, ToolCallChunkBlock
from ghrah.chat.format import LLMResponse, LLMStreamEvent
from ghrah.core.events import ActionChainUpdatedEvent, CoreEvent, GenerationPreviewEvent
from ghrah.core.exceptions import AgentError
from ghrah.types.config_types import AgentConfig
from ghrah.types.results import ActionOutcome, ActionResult


class _Ability(Ability):
    def __init__(self, name: str) -> None:
        self._name = name
        self.seen: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return self._name

    async def execute(self, call: OperationCall, services: ExecutionServices) -> ActionResult:
        self.seen.append(dict(call.arguments))
        return ActionResult(outcome=ActionOutcome.SUCCESS, data={"response": "ok"})

    def get_hooks(self) -> list[Hook]:
        return []

    def bind_tool(self) -> dict[str, Any] | None:
        return None


class _StopOnce(Hook):
    hook_point = HookPoint.AFTER_ACTION

    async def should_trigger(self, call: OperationCall, services: ExecutionServices) -> bool:
        return True

    async def execute(
        self,
        call: OperationCall,
        services: ExecutionServices,
        result: ActionResult | None = None,
    ) -> HookResult:
        return HookResult.stop(message="done")


class _Publisher:
    def __init__(self) -> None:
        self.events: list[CoreEvent] = []

    async def publish(self, event: CoreEvent) -> None:
        self.events.append(event)


class _ScriptedStream:
    def __init__(self, events: list[LLMStreamEvent]) -> None:
        self.events = events
        self.generate_calls = 0
        self.closed = False

    async def stream(self, messages: list[Any], tools: list[dict[str, Any]] | None = None) -> Any:
        try:
            for event in self.events:
                yield event
        finally:
            self.closed = True

    async def generate(
        self, messages: list[Any], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        self.generate_calls += 1
        raise AssertionError("native stream must not fall back to generate")


class _ScriptedGenerate:
    def __init__(self, response: LLMResponse) -> None:
        self.response = response
        self.calls = 0

    async def generate(
        self, messages: list[Any], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        self.calls += 1
        return self.response


class _UnavailableStream(_ScriptedGenerate):
    async def stream(self, messages: list[Any], tools: list[dict[str, Any]] | None = None) -> Any:
        raise NotImplementedError("native stream is unavailable")
        yield


class _HangingStream:
    def __init__(self) -> None:
        self.resumed = asyncio.Event()
        self.closed = False

    async def stream(self, messages: list[Any], tools: list[dict[str, Any]] | None = None) -> Any:
        try:
            yield LLMStreamEvent(block=TextBlock(text="partial"))
            self.resumed.set()
            await asyncio.Future()
        finally:
            self.closed = True


class _FailingStream:
    async def stream(self, messages: list[Any], tools: list[dict[str, Any]] | None = None) -> Any:
        yield LLMStreamEvent(block=TextBlock(text="oops"))
        raise RuntimeError("provider down")


def _agent(llm: Any, *abilities: Ability) -> tuple[Any, _Publisher]:
    from ghrah.agents.builder import AgentBuilder

    agent = AgentBuilder.from_config(AgentConfig(name="writer"))
    for ability in abilities:
        agent.register_ability(ability)
    publisher = _Publisher()
    agent._event_publisher = publisher
    agent._all_hooks.append(_StopOnce())
    agent._llm = llm
    agent._iteration_state.reset()
    return agent, publisher


def _ai_text(agent: Any) -> list[str]:
    return [
        message.text for message in agent._context_manager.get_messages() if message.role == "ai"
    ]


def _previews(publisher: _Publisher) -> list[GenerationPreviewEvent]:
    return [event for event in publisher.events if isinstance(event, GenerationPreviewEvent)]


def _same_answer() -> LLMResponse:
    return LLMResponse(content_blocks=[TextBlock(text="hello from the model")])


async def test_streaming_commit_matches_generate_and_coalesces_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ghrah.agents.base.time.monotonic", lambda: 1_000.0)
    answer = _same_answer()
    streamed = _ScriptedStream(
        [
            LLMStreamEvent(block=TextBlock(text="hello fro")),
            LLMStreamEvent(block=TextBlock(text="m the model")),
            LLMStreamEvent(response=answer),
        ]
    )
    stream_agent, stream_publisher = _agent(streamed, _Ability("conversation"))
    await stream_agent._drive_loop(
        delivery_context={"room_id": "room-1", "project_id": "p1", "agent_id": "a1"}
    )

    generated = _ScriptedGenerate(answer)
    generate_agent, generate_publisher = _agent(generated, _Ability("conversation"))
    await generate_agent._drive_loop(
        delivery_context={"room_id": "room-1", "project_id": "p1", "agent_id": "a1"}
    )

    assert _ai_text(stream_agent) == _ai_text(generate_agent) == ["hello from the model"]
    assert streamed.generate_calls == 0
    assert generated.calls == 1
    assert streamed.closed
    assert _previews(generate_publisher) == []
    previews = _previews(stream_publisher)
    assert [preview.status for preview in previews] == ["open", "completed"]
    assert previews[0].text == "hello fro"
    assert previews[1].text == "hello from the model"
    assert previews[0].cursor == 1 and previews[1].cursor == 2
    assert previews[0].delivery_context == {
        "room_id": "room-1",
        "project_id": "p1",
        "agent_id": "a1",
    }
    assert (
        stream_agent._context_manager.active_head.metadata["response_metadata"]["generation_id"]
        == previews[0].generation_id
    )
    assert any(isinstance(event, ActionChainUpdatedEvent) for event in stream_publisher.events)


async def test_tool_call_uses_terminal_arguments_only() -> None:
    answer = LLMResponse(
        content_blocks=[
            TextBlock(text="looking"),
            ToolCallBlock(id="c1", name="read", arguments={"path": "notes.md"}),
        ]
    )
    llm = _ScriptedStream(
        [
            LLMStreamEvent(block=TextBlock(text="looking")),
            LLMStreamEvent(
                block=ToolCallChunkBlock(index=0, id="c1", name="read", arguments_chunk='{"path":')
            ),
            LLMStreamEvent(block=ToolCallChunkBlock(index=0, arguments_chunk='"notes.md"}')),
            LLMStreamEvent(response=answer),
        ]
    )
    ability = _Ability("read")
    agent, _publisher = _agent(llm, ability)

    await agent._drive_loop(delivery_context={"room_id": "room-1"})

    assert ability.seen == [{"path": "notes.md"}]
    ai = [message for message in agent._context_manager.get_messages() if message.role == "ai"]
    assert [(call.name, call.arguments) for call in ai[0].tool_calls] == [
        ("read", {"path": "notes.md"})
    ]


async def test_cancel_closes_stream_and_does_not_commit_partial_text() -> None:
    llm = _HangingStream()
    agent, publisher = _agent(llm, _Ability("conversation"))
    task = asyncio.create_task(
        agent._drive_loop(
            delivery_context={"room_id": "room-1", "project_id": "p1", "agent_id": "a1"}
        )
    )
    await llm.resumed.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert llm.closed
    assert agent._context_manager.in_iteration is False
    assert all("partial" not in text for text in _ai_text(agent))
    previews = _previews(publisher)
    assert [preview.status for preview in previews] == ["open", "cancelled"]
    assert previews[-1].text == "partial"
    assert not any(isinstance(event, ActionChainUpdatedEvent) for event in publisher.events)


async def test_provider_failure_after_preview_does_not_commit() -> None:
    agent, publisher = _agent(_FailingStream(), _Ability("conversation"))

    try:
        await agent._drive_loop(delivery_context={"room_id": "room-1"})
    except AgentError:
        pass
    else:
        raise AssertionError("provider failure must leave the action")

    assert agent._context_manager.in_iteration is False
    assert _ai_text(agent) == []
    assert [preview.status for preview in _previews(publisher)] == ["open", "failed"]


async def test_unimplemented_stream_keeps_whole_response_without_preview() -> None:
    answer = _same_answer()
    llm = _UnavailableStream(answer)
    agent, publisher = _agent(llm, _Ability("conversation"))

    await agent._drive_loop(delivery_context={"room_id": "room-1"})

    assert llm.calls == 1
    assert _ai_text(agent) == ["hello from the model"]
    assert _previews(publisher) == []


async def test_reasoning_stream_is_previewed_before_answer_text() -> None:
    answer = LLMResponse(
        content_blocks=[ReasoningBlock(reasoning="checking input"), TextBlock(text="answer")]
    )
    llm = _ScriptedStream(
        [
            LLMStreamEvent(block=ReasoningBlock(reasoning="checking input")),
            LLMStreamEvent(block=TextBlock(text="answer")),
            LLMStreamEvent(response=answer),
        ]
    )
    agent, publisher = _agent(llm, _Ability("conversation"))
    await agent._drive_loop(delivery_context={"room_id": "room-1"})
    previews = _previews(publisher)
    assert previews[0].text == ""
    assert previews[0].reasoning == "checking input"
    assert previews[-1].text == "answer"
    assert previews[-1].reasoning == "checking input"
    assert _ai_text(agent) == ["answer"]


async def test_discarded_reasoning_is_cancelled_when_retry_only_calls_end_task() -> None:
    from ghrah.ability.builtin.core.operations.end_task import EndTaskAbility

    class RetryStream:
        calls = 0

        async def stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield LLMStreamEvent(block=ReasoningBlock(reasoning="discarded reasoning"))
                yield LLMStreamEvent(
                    response=LLMResponse(
                        content_blocks=[ReasoningBlock(reasoning="discarded reasoning")]
                    )
                )
            else:
                yield LLMStreamEvent(
                    response=LLMResponse(
                        content_blocks=[
                            ToolCallBlock(
                                id="finish", name="end_task", arguments={"summary": "done"}
                            )
                        ]
                    )
                )

    llm = RetryStream()
    agent, publisher = _agent(llm, EndTaskAbility())
    await agent._drive_loop(delivery_context={"room_id": "room-1"})
    previews = _previews(publisher)
    assert llm.calls == 2
    assert [event.status for event in previews] == ["open", "cancelled"]
    assert len({event.generation_id for event in previews}) == 1
    assert previews[-1].cursor > previews[0].cursor
    assert agent._iteration_state.last_action_result.data["response"] == "done"
    assert all("discarded reasoning" not in text for text in _ai_text(agent))
