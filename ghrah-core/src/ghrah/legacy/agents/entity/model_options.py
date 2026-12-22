"""Agent 默认与分支配置共同使用的模型参数。"""

from __future__ import annotations

from typing import Literal

from ghrah.legacy.errors import CoreError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ModelOptions(BaseModel):
    """显式设置覆盖端点默认值，空值使用端点或 Core 默认。"""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    context_window_tokens: int | None = Field(default=None, ge=256, le=2**31 - 1)
    max_output_tokens: int | None = Field(default=None, ge=1, le=2**31 - 1)
    compaction_threshold: int | None = Field(default=None, ge=1, le=100)
    payload_fold_percent: int | None = Field(
        default=None, ge=1, le=100, exclude_if=lambda value: value is None
    )
    compaction_mode: Literal["auto", "overflow", "manual"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    compaction_model_endpoint: str | None = Field(
        default=None, max_length=256, exclude_if=lambda value: value is None
    )
    compaction_max_output_tokens: int | None = Field(
        default=None, ge=1, le=2**31 - 1, exclude_if=lambda value: value is None
    )
    tools: bool | None = None
    vision: bool | None = None
    reasoning: bool | None = None
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    top_k: int | None = Field(default=None, ge=1, le=2**31 - 1)

    @field_validator("compaction_model_endpoint")
    @classmethod
    def valid_compaction_endpoint(cls, value: str | None) -> str | None:
        """单独指定摘要模型时要求有效的端点名。"""
        if value is not None:
            if not value.strip():
                raise ValueError("摘要端点名不能为空")
            value.encode("utf-8")
        return value

    def compaction_target(self, dialogue: str | None) -> tuple[str | None, ModelOptions]:
        """同端点沿用对话容量覆盖，换端点时使用新端点自己的窗口及默认输出。"""
        endpoint = self.compaction_model_endpoint or dialogue
        same = endpoint == dialogue
        return endpoint, ModelOptions(
            context_window_tokens=self.context_window_tokens if same else None,
            max_output_tokens=self.compaction_max_output_tokens
            or (self.max_output_tokens if same else None),
        )

    @classmethod
    def validate_wire(cls, value: object) -> ModelOptions:
        """在管理面和模型进程上统一校验配置字段。"""
        try:
            return cls.model_validate(value)
        except ValidationError as exc:
            raise CoreError("INVALID_ARGUMENT", "模型配置字段无效") from exc
