"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
from dataclasses import dataclass
from typing import Protocol

from .ability_access import AbilityAccess
from .ability_records import BoundTool, JsonValue
from .actor import Message, ModelError
from .agent_directory import AgentDirectory, AgentRun
from .errors import CoreError
from .message_records import DeliveryClaim, MessageKind, TurnRecord
from .message_service import MessageService
from .validation import identifier

MAX_TOOL_CALLS = 8


@dataclass(frozen=True, slots=True)
class ToolCall:
    """模型请求调用一个当前工具表中的名称。"""

    call_id: str
    name: str
    arguments: dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ToolResult:
    """回到模型的工具结果，与请求使用同一调用编号。"""

    call_id: str
    value: JsonValue


type ModelInput = Message | ToolCall | ToolResult


class ToolModel(Protocol):
    """宿主注入的结构化模型端口。"""

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> str | ToolCall:
        """返回本轮回复或请求执行一个可见工具。"""
        ...


class TurnExecutor:
    """在明确的投递领取范围内推进一个模型轮次。"""

    def __init__(
        self, agents: AgentDirectory, messages: MessageService, abilities: AbilityAccess
    ) -> None:
        self._agents = agents
        self._messages = messages
        self._abilities = abilities

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """领取并推进一个待处理轮次，调用之间重新校验领取与授权。"""
        claim = self._messages.claim(run)
        if claim is None:
            return None
        try:
            reply = await self._generate(claim, model)
            return self._messages.complete(
                claim, reply if claim.turn.message.kind == MessageKind.REQUEST else None
            )
        except asyncio.CancelledError:
            self._messages.abort(run.agent_id, claim.turn.turn_id)
            raise
        except (CoreError, ModelError) as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
            return self._messages.fail(claim, exc.code)

    async def _generate(self, claim: DeliveryClaim, model: ToolModel) -> str:
        config = self._agents.get(claim.run.agent_id)
        inputs: list[ModelInput] = (
            [Message("system", config.system_prompt)] if config.system_prompt else []
        )
        inputs.extend(self._messages.context(claim))
        inputs.append(Message("user", claim.turn.message.text))
        seen: set[str] = set()
        while True:
            self._messages.require_claim(claim)
            tools = self._abilities.tools(claim.run)
            answer = await _model_step(model, tuple(inputs), tools)
            if isinstance(answer, str):
                return answer
            if not isinstance(answer, ToolCall):
                raise CoreError("INVALID_MODEL_OUTPUT", "模型返回了无效的轮次动作")
            identifier(answer.call_id, "工具调用标识")
            if answer.call_id in seen or len(seen) >= MAX_TOOL_CALLS:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复或超出轮次预算")
            tool = next((item for item in tools if item.name == answer.name), None)
            if tool is None:
                raise CoreError("ABILITY_DENIED", "模型请求了未获授的工具")
            self._messages.require_claim(claim)
            result = await self._abilities.execute(claim.run, tool, answer.arguments)
            seen.add(answer.call_id)
            inputs.extend((answer, ToolResult(answer.call_id, result)))


async def _model_step(
    model: ToolModel, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
) -> str | ToolCall:
    try:
        return await model.step(inputs, tools)
    except ModelError:
        raise
    except Exception as exc:
        raise ModelError("MODEL_FAILED") from exc
