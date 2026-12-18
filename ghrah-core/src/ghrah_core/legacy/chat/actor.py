"""固定文本 Agent 的可注入模型与串行接收入口。"""

from dataclasses import dataclass
from typing import Literal, Protocol

from ghrah_core.legacy.chat.content import ContentBlock
from ghrah_core.legacy.chat.runner import AgentRunner
from ghrah_core.legacy.validation import MAX_TEXT_BYTES as MAX_TEXT_BYTES
from ghrah_core.legacy.validation import encoded_size as encoded_size

MAX_REPLY_BYTES = 16384


@dataclass(frozen=True, slots=True)
class Message:
    """模型端口的文本消息。"""

    role: Literal["system", "user", "assistant"]
    text: str
    blocks: tuple[ContentBlock, ...] = ()
    room: tuple[str, str] | None = None


class TextModel(Protocol):
    """由宿主装配的一次性文本生成端口。"""

    async def generate(self, messages: tuple[Message, ...]) -> str:
        """返回这一轮的最终文本。"""
        ...


class ModelError(ValueError):
    """可写入轮次状态的模型失败。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ActorAgent:
    """在唯一 Runner 上使用提示词和已完成的上下文推进文本轮次。"""

    def __init__(self, name: str, system_prompt: str, model: TextModel) -> None:
        self.name = name
        self._system = (Message("system", system_prompt),) if system_prompt else ()
        self._model = model
        self._runner = AgentRunner(name)

    async def receive(self, history: tuple[Message, ...], text: str) -> str:
        """使用本轮输入与最近完成的历史生成一条文本回复。"""

        async def generate() -> str:
            try:
                reply = await self._model.generate((*self._system, *history, Message("user", text)))
            except ModelError:
                raise
            except Exception as exc:
                raise ModelError("MODEL_FAILED") from exc
            if not isinstance(reply, str) or not reply.strip():
                raise ModelError("EMPTY_REPLY")
            try:
                size = encoded_size(reply)
            except UnicodeError as exc:
                raise ModelError("INVALID_REPLY") from exc
            if size > MAX_REPLY_BYTES:
                raise ModelError("REPLY_TOO_LARGE")
            return reply

        return await self._runner.run(generate)

    async def aclose(self) -> None:
        """取消运行中的进程内推理并等待 Runner 退出。"""
        await self._runner.close()
