"""Agent 默认与分支配置共同使用的模型参数。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ghrah_core.legacy.errors import CoreError


class ModelOptions(BaseModel):
    """显式设置覆盖端点默认值，空值使用端点或 Core 默认。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    context_window_tokens: int | None = Field(default=None, ge=256, le=2**31 - 1)
    max_output_tokens: int | None = Field(default=None, ge=1, le=2**31 - 1)
    compaction_threshold: int | None = Field(default=None, ge=1, le=100)
    tools: bool | None = None
    vision: bool | None = None
    reasoning: bool | None = None
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    top_k: int | None = Field(default=None, ge=1, le=2**31 - 1)

    @classmethod
    def validate_wire(cls, value: object) -> ModelOptions:
        """在管理面和模型进程上统一校验配置字段。"""
        try:
            return cls.model_validate(value)
        except ValidationError as exc:
            raise CoreError("INVALID_ARGUMENT", "模型配置字段无效") from exc
