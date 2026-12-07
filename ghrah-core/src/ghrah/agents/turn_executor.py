"""Core 的结构化模型与工具循环，不依赖具体模型后端。"""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import BoundTool, JsonValue
from ghrah.agents.directory import AgentRun
from ghrah.agents.model_usage import MeteredReply, ModelUsage
from ghrah.agents.termination import TurnCompletion
from ghrah.chat.actor import Message, ModelError
from ghrah.communication.records import DeliveryClaim, MessageKind, TurnRecord
from ghrah.communication.service import MessageService
from ghrah.errors import CoreError
from ghrah.validation import identifier

MAX_TOOL_CALLS = 8


@dataclass(frozen=True, slots=True)
class ToolCall:
    """模型请求调用一个当前工具表中的名称。"""

    call_id: str
    name: str
    arguments: dict[str, JsonValue]
    visible_text: str = ""


@dataclass(frozen=True, slots=True)
class ToolResult:
    """回到模型的工具结果，与请求使用同一调用编号。"""

    call_id: str
    value: JsonValue


type ModelInput = Message | ToolCall | ToolResult


@dataclass(frozen=True, slots=True)
class _ActiveCall:
    claim: DeliveryClaim
    visible_text: str
    previous_text: str


class ToolModel(Protocol):
    """宿主注入的结构化模型端口。"""

    supports_conversation: bool

    async def step(
        self, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
    ) -> str | ToolCall | MeteredReply:
        """返回本轮回复或请求执行一个可见工具。"""
        ...


class TurnExecutor:
    """在明确的投递领取范围内推进一个模型轮次。"""

    def __init__(
        self,
        messages: MessageService,
        abilities: AbilityAccess,
        usage: ModelUsage,
    ) -> None:
        self._messages = messages
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        self._current: ContextVar[_ActiveCall | None] = ContextVar("ability_call", default=None)

    def active_session(self, run: AgentRun) -> str | None:
        """返回当前调用任务的有效轮次会话。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        return self._messages.require_claim(current.claim).delivery.session_id

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取当前工具调用的可见文本及本轮前一次可见回复。"""
        current = self._current.get()
        if current is None or current.claim.run != run:
            return None
        self._messages.require_claim(current.claim)
        return current.visible_text, current.previous_text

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
            try:
                self._messages.abort_claim(claim)
            except CoreError as exc:
                if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                    raise
            raise
        except (CoreError, ModelError) as exc:
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                raise
            return self._messages.fail(claim, exc.code)

    async def _generate(self, claim: DeliveryClaim, model: ToolModel) -> str:
        config = claim.configuration.configuration
        inputs: list[ModelInput] = (
            [Message("system", config.system_prompt)] if config.system_prompt else []
        )
        inputs.extend(self._messages.context(claim))
        inputs.append(claim.turn.message.prompt())
        seen: set[str] = set()
        previous_text = ""
        while True:
            self._messages.require_claim(claim)
            tools = self._abilities.tools(claim.run)
            self._chains.step(claim, "model_requested")
            answer = await _model_step(model, tuple(inputs), tools)
            receipt = answer if isinstance(answer, MeteredReply) else None
            if receipt:
                self._usage.record(claim, receipt)
            self._chains.step(claim, "model_replied", call_id=receipt.call_id if receipt else None)
            if receipt:
                if receipt.error is not None:
                    raise ModelError(receipt.error)
                answer = receipt.text
            if isinstance(answer, str):
                self._messages.require_claim(claim)
                if getattr(
                    model, "supports_conversation", False
                ) is not True or not self._abilities.allows_conversation(claim.run):
                    raise CoreError("CONVERSATION_UNAVAILABLE", "当前轮次未启用纯文本对话")
                return answer
            if not isinstance(answer, ToolCall) or not isinstance(answer.visible_text, str):
                raise CoreError("INVALID_MODEL_OUTPUT", "模型返回了无效的轮次动作")
            identifier(answer.call_id, "工具调用标识")
            if answer.call_id in seen or len(seen) >= MAX_TOOL_CALLS:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复或超出轮次预算")
            tool = next((item for item in tools if item.name == answer.name), None)
            if tool is None:
                raise CoreError("ABILITY_DENIED", "模型请求了未获授的工具")
            self._messages.require_claim(claim)
            self._chains.step(
                claim, "tool_requested", call_id=answer.call_id, tool_name=answer.name
            )
            token = self._current.set(_ActiveCall(claim, answer.visible_text, previous_text))
            try:
                result = await self._abilities.execute(claim.run, tool, answer.arguments)
            finally:
                self._current.reset(token)
            self._chains.step(claim, "tool_returned", call_id=answer.call_id, tool_name=answer.name)
            if isinstance(result, TurnCompletion):
                return result.text
            if answer.visible_text.strip():
                previous_text = answer.visible_text
            seen.add(answer.call_id)
            inputs.extend((answer, ToolResult(answer.call_id, result)))


async def _model_step(
    model: ToolModel, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...]
) -> str | ToolCall | MeteredReply:
    try:
        return await model.step(inputs, tools)
    except ModelError:
        raise
    except Exception as exc:
        raise ModelError("MODEL_FAILED") from exc
