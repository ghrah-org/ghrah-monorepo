"""Agent 的持久身份、配置与受信运行回执。"""

import math
from dataclasses import dataclass

from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import (
    identifier,
    text_value,
)


@dataclass(frozen=True, slots=True)
class AgentTemplate:
    """宿主允许用来创建 Agent 的配置模板。"""

    template_id: str
    model_endpoint: str | None = None
    system_prompt: str = ""
    max_iterations: int = -1
    communication_timeout: float = 300.0

    def __post_init__(self) -> None:
        identifier(self.template_id, "模板标识")
        self._validate_config(self.model_endpoint, self.system_prompt)
        self._validate_limits(self.max_iterations, self.communication_timeout)

    @staticmethod
    def _validate_limits(iterations: int, timeout: float) -> None:
        if (
            type(iterations) is not int
            or not -1 <= iterations <= 2**53 - 1
            or type(timeout) not in (float, int)
            or not -1 <= timeout <= 2**53 - 1
            or not math.isfinite(timeout)
        ):
            raise CoreError("INVALID_ARGUMENT", "迭代上限或通信超时无效")

    @staticmethod
    def _validate_config(model_endpoint: str | None, system_prompt: str) -> None:
        if model_endpoint is not None:
            text_value(model_endpoint, "模型端点", max_length=256)
        text_value(system_prompt, "系统提示词", max_length=65536, allow_blank=True)


@dataclass(frozen=True, slots=True)
class AgentRecord:
    """稳定身份及最近配置，运行状态取自当前实例回执。"""

    agent_id: str
    name: str
    template_id: str
    model_endpoint: str | None
    system_prompt: str
    config_revision: int
    instance_id: str | None
    model_options: dict[str, int | float | bool | str]
    max_iterations: int
    communication_timeout: float


@dataclass(frozen=True, slots=True)
class AgentRun:
    """由受信宿主提交的运行实例归属。"""

    agent_id: str
    instance_id: str
