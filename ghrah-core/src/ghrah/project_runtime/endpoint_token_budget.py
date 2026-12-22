"""受管端点声明的 Token 窗口和本地文本估算。"""

from __future__ import annotations

from dataclasses import dataclass

from agentconf.models.resolved import ResolvedModelEndpoint
from ghrah.legacy.agents.entity.turn_contracts import ModelInputBudget
from ghrah.legacy.agents.service.model_tool_wire import read_inputs, tool_body
from ghrah_kernel.payloads import encode_payload

_OUTPUT_FIELDS = {
    "openai.chat_completions": "max_completion_tokens",
    "openai.responses": "max_output_tokens",
    "anthropic.messages": "max_tokens",
}
FALLBACK_OUTPUT_TOKENS = 2048
_RESPONSES_MINIMUM = 16


@dataclass(frozen=True, slots=True)
class EndpointTokenLimits:
    """与端点修订绑定的显式窗口及输出预留。"""

    window: int | None
    output: int
    responses: bool = False

    @classmethod
    def resolve(
        cls,
        endpoint: ResolvedModelEndpoint,
        window_override: int | None = None,
        output_override: int | None = None,
    ) -> EndpointTokenLimits | None:
        """只以未失效档案显式声明的容量限制推理。"""
        stale = endpoint.metadata is not None and endpoint.metadata.stale
        caps = endpoint.capabilities
        sources = endpoint.capability_sources
        window, cap = window_override, None
        if not stale:
            window = window or _declared(
                getattr(caps, "max_context_length", None), sources.get("max_context_length")
            )
            cap = _declared(
                getattr(caps, "max_output_length", None), sources.get("max_output_length")
            )
        minimum = _RESPONSES_MINIMUM if endpoint.connection.api_format == "openai.responses" else 1
        output = output_override
        if output is None:
            output = cap if window is None else max(minimum, window // 4)
            if output is not None and cap is None:
                output = min(output, FALLBACK_OUTPUT_TOKENS)
        if output is None:
            return None
        if cap is not None:
            output = min(output, cap)
        if window is not None:
            output = min(output, window - 1)
        return (
            cls(window, output, endpoint.connection.api_format == "openai.responses")
            if output >= minimum
            else None
        )

    @classmethod
    def from_wire(cls, value: object) -> EndpointTokenLimits | None:
        """接纳受管工作进程回传的同修订预算。"""
        if not isinstance(value, dict):
            return None
        window, output = value.get("window"), value.get("output")
        if (
            "window" in value
            and type(output) is int
            and output > 0
            and (window is None or (type(window) is int and output < window))
        ):
            return cls(window, output, value.get("responses") is True)
        return None

    def wire(self) -> dict[str, int | None]:
        """返回不含凭证的有效 Token 预算。"""
        return {
            "window": self.window,
            "output": self.output,
            **({"responses": True} if self.responses else {}),
        }

    def cap_response(self, api_format: str, body: dict) -> None:
        """将预留输出上限传给实际模型接口。"""
        body[_OUTPUT_FIELDS[api_format]] = self.output

    def measure(self, request: dict, ipc_limit: int | None) -> ModelInputBudget:
        """以模型可见文本的 UTF-8 JSON 体积作保守估算。"""
        encoded_bytes = len(encode_payload(request))
        # 附件在模型进程解析，引用体积无法代表视觉或文件 Token。
        if "attachment_token" in request or not isinstance(request.get("messages"), list):
            return ModelInputBudget(
                encoded_bytes,
                ipc_limit,
                context_window_tokens=self.window,
                reserved_output_tokens=self.output,
            )
        messages = request["messages"]
        tools = request.get("tools") or ()
        content = tool_body(read_inputs(messages), tuple(tools), responses=self.responses)
        # 按实际分组后的消息计入角色与协议包裹开销，系统指令独立计一条。
        count = len(content["input" if self.responses else "messages"])
        framing = 16 + 8 * (count + int("instructions" in content) + len(tools))
        estimate = len(encode_payload(content)) + framing
        return ModelInputBudget(encoded_bytes, ipc_limit, estimate, self.window, self.output)


def _declared(value: object, source: str | None) -> int | None:
    return value if source and source != "default" and type(value) is int and value > 0 else None
