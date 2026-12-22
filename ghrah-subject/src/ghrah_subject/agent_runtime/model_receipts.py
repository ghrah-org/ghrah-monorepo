"""归一化受管模型返回的 Token 计量。"""

from dataclasses import dataclass

from ghrah.legacy.agents.entity.model_usage import TokenUsage
from ghrah.legacy.agents.entity.turn_state import ToolCall
from ghrah.legacy.agents.service.model_usage import token_count
from ghrah.legacy.chat.actor import ModelError


@dataclass(frozen=True, slots=True)
class EndpointReply:
    """保留已收到的计量及可用的模型文本。"""

    text: str | None
    usage: TokenUsage | None
    error: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    diagnostic: str | None = None

    def require_text(self) -> str:
        """为固定聊天调用端保留文本和失败码契约。"""
        if self.error is not None or self.text is None:
            raise ModelError(self.error or "INVALID_MODEL_OUTPUT")
        return self.text


def read_usage(api_format: str, value: object) -> TokenUsage | None:
    """解释三种接口的输入总量及缓存拆分，缺失计量保持为空。"""
    if not isinstance(value, dict):
        return None
    chat = api_format == "openai.chat_completions"
    inputs = token_count(value.get("prompt_tokens" if chat else "input_tokens"))
    outputs = token_count(value.get("completion_tokens" if chat else "output_tokens"))
    if inputs is None or outputs is None:
        return None
    if api_format == "anthropic.messages":
        read = token_count(value.get("cache_read_input_tokens"))
        write = token_count(value.get("cache_creation_input_tokens"))
        return TokenUsage(inputs + (read or 0) + (write or 0), outputs, read, write)
    details = value.get("prompt_tokens_details" if chat else "input_tokens_details")
    if not isinstance(details, dict):
        details = {}
    return TokenUsage(
        inputs,
        outputs,
        token_count(details.get("cached_tokens")),
        token_count(details.get("cache_write_tokens")),
    )
