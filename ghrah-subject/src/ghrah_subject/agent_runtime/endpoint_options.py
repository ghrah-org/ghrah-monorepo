"""把分支模型配置转换为已支持的端点协议字段。"""

from pathlib import Path

from ghrah.legacy.agents.entity.model_options import ModelOptions
from ghrah.project_runtime.endpoint_token_budget import EndpointTokenLimits

from .settings import AgentSettings, ConfigurationError, resolve_endpoint

CHAT = "openai.chat_completions"
RESPONSES = "openai.responses"
MESSAGES = "anthropic.messages"


def model_parameters(api_format: str, options: ModelOptions, reasoning: bool) -> dict:
    """构造端点请求参数，并明确拒绝适配器无法提交的覆盖项。"""
    params = options.model_dump(include={"temperature", "top_p", "top_k"}, exclude_none=True)
    if options.top_k is not None and api_format != MESSAGES:
        raise ConfigurationError("此模型接口不支持 Top K 采样")
    if api_format == MESSAGES:
        if options.temperature is not None and options.temperature > 1:
            raise ConfigurationError("Messages 接口的温度最大为 1")
        if options.temperature is not None and options.top_p is not None:
            raise ConfigurationError("Messages 接口只能选用温度或 Top p 之一")
    effort = options.reasoning_effort
    if effort is None:
        return params
    if not reasoning:
        raise ConfigurationError("当前模型端点未启用推理强度控制")
    if api_format == CHAT:
        return {**params, "reasoning_effort": effort}
    if api_format == RESPONSES:
        return {**params, "reasoning": {"effort": effort}}
    return {**params, "thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}


def endpoint_profile(name: str | None, database: Path | None) -> dict | None:
    """读取可展示的 Agentconf 能力与窗口，隔离凭证和连接参数。"""
    if name is None:
        return None
    try:
        endpoint = resolve_endpoint(AgentSettings("", "", name, database))
    except ConfigurationError:
        return None
    caps = endpoint.capabilities
    format_name = endpoint.connection.api_format
    limits = EndpointTokenLimits.resolve(endpoint)
    return {
        "api_format": format_name,
        "model": endpoint.model.model_name,
        "context_window_tokens": limits.window if limits else None,
        "tools": format_name in (CHAT, RESPONSES) and caps.supports_function_calling,
        "vision": caps.supports_vision,
        "reasoning": caps.supports_reasoning,
    }
