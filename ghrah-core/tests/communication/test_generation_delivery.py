# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""正式回复从同轮持久节点重建流式生成关联。"""

from types import SimpleNamespace

import pytest
from _helpers import ScriptedLLM

from ghrah.ability.builtin.core.operations.end_task import EndTaskAbility
from ghrah.ability.execution.hooks import Hook, HookPoint, HookResult
from ghrah.chat.content import TextBlock
from ghrah.chat.format import LLMResponse, LLMStreamEvent
from ghrah.core.events import GenerationPreviewEvent

pytest_plugins = ["test_turn_lifecycle"]


class _Stream(ScriptedLLM):
    async def stream(self, messages, tools=None):
        yield LLMStreamEvent(block=TextBlock(text="answer"))
        yield LLMStreamEvent(response=LLMResponse(content_blocks=[TextBlock(text="answer")]))


class _RouteAtLimit(Hook):
    hook_point = HookPoint.ON_MAX_ITERATIONS

    async def should_trigger(self, call, services):
        return True

    async def execute(self, call, services, result=None):
        return HookResult(should_continue=False, route_to="end_task")


@pytest.mark.parametrize("routed", [False, True])
async def test_generation_survives_synthetic_final_node_without_leaking_to_next_turn(
    runtime, routed
):
    agent, backend, mm = runtime
    await mm.close()
    await mm.open(start_dispatcher=False)
    await mm.bind_atomic(agent)
    agent._llm = _Stream([])
    if routed:
        agent.register_ability(EndTaskAbility())
        agent._hook_store.remove_owner("conversation")
        agent._all_hooks.append(_RouteAtLimit())
        agent.config.max_iterations = 1
    previews = []

    async def publish(event):
        if isinstance(event, GenerationPreviewEvent):
            previews.append(event)

    agent._event_publisher = SimpleNamespace(publish=publish)
    request = await mm.send_external(
        sender="user",
        recipient_ids=("agent",),
        content="first",
        idempotency_key="first",
        metadata={"room_id": "room"},
    )
    await mm.dispatch_pending()
    (reply,) = await mm.get_replies(request.message_id)
    assert reply.content == "answer"
    generation_id = previews[-1].generation_id
    assert reply.metadata["room_data"]["generation_id"] == generation_id
    final_node = await backend.load_node("agent", reply.origin_node_id)
    if routed:
        assert "generation_id" not in final_node.metadata.get("response_metadata", {})
        parent = await backend.load_node("agent", final_node.parent_id)
        assert parent.metadata["response_metadata"]["generation_id"] == generation_id
        assert final_node.turn_id == parent.turn_id
    else:
        assert final_node.metadata["response_metadata"]["generation_id"] == generation_id

    # 下一轮没有原生流时，不能把上轮的生成标识误带到正式回复中。
    agent._llm = ScriptedLLM(["next"])
    request = await mm.send_external(
        sender="user",
        recipient_ids=("agent",),
        content="second",
        idempotency_key="second",
        metadata={"room_id": "room"},
    )
    await mm.dispatch_pending()
    (reply,) = await mm.get_replies(request.message_id)
    assert reply.content == "next"
    assert "room_data" not in reply.metadata
