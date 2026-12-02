# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""agentic 引擎：一次检查 = 一次受预算约束的只读探索 + 一次结构化提交。

设计要点：

- **检查项固定**（rubric 六项），自由的是"先看什么"——报告结构因此稳定，下游可消费；
- **提交即终止**：``submit_findings`` 是唯一被接受的产出方式，模型无法用"写一段
  JSON 文本"绕过 schema；
- **超预算即失败**：宁可 ``failed`` 也不交半成品报告，半成品报告会被下游当成
  一次完整判定。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from ghrah.chat.message import ChatMessage
from ghrah.chat.response import extract_token_usage
from pydantic import BaseModel, ConfigDict, ValidationError

from ghrah.subject.quality.checks import SKILL_CHECKS
from ghrah.subject.quality.engine.base import EngineEvent, EngineOutcome
from ghrah.subject.quality.engine.prompt import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    build_user_message,
    submit_tool_schema,
)
from ghrah.subject.quality.engine.tools import PackageToolbox
from ghrah.subject.quality.errors import (
    QualityBudgetExceededError,
    QualityCheckError,
    QualityEngineError,
)
from ghrah.subject.quality.facts import PackageFacts
from ghrah.subject.quality.models import (
    Budget,
    CheckTask,
    EngineInfo,
    ItemStatus,
    Severity,
    StaticItem,
)

__all__ = ["AgentCheckEngine"]

_MAX_EMPTY_TURNS = 2
"""模型连续多少轮不调工具就判定"它不会提交了"。"""

_MAX_INVALID_SUBMISSIONS = 2
"""``submit_findings`` 参数不合法时，允许模型收到错误后重试的次数。"""

type TrajectoryWriter = Callable[[dict[str, Any]], None]


class _SubmissionItem(BaseModel):
    """引擎提交的单条结论（schema 与 rubric 一致）。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    severity: Severity
    status: ItemStatus
    detail: str = ""
    location: str = ""
    evidence: list[str] = []
    suggestion: str = ""


class _Submission(BaseModel):
    """引擎提交的整体结论。"""

    model_config = ConfigDict(extra="forbid")

    items: list[_SubmissionItem] = []


class AgentCheckEngine:
    """调用模型做判定的引擎。

    Args:
        llm: 已按端点创建好的格式适配器（``ChatFormat``）
        toolbox: 只读包内工具面
        body_limit: 首条消息里正文注入上限（字符）
        trajectory: 轨迹写入回调（可选；不参与判定）
    """

    def __init__(
        self,
        *,
        llm: Any,
        toolbox: PackageToolbox,
        body_limit: int = 32_000,
        trajectory: TrajectoryWriter | None = None,
        prompt_version: str = PROMPT_VERSION,
    ) -> None:
        self._llm = llm
        self._toolbox = toolbox
        self._body_limit = body_limit
        self._trajectory = trajectory
        self._prompt_version = prompt_version

    async def run(
        self,
        *,
        task: CheckTask,
        facts: PackageFacts,
        budget: Budget,
        on_event: Any = None,
    ) -> EngineOutcome:
        """跑一次受预算约束的检查。

        Args:
            task: 检查任务
            facts: 取证事实
            budget: 预算上限
            on_event: 进度回调

        Returns:
            检查项 + 引擎信息

        Raises:
            QualityBudgetExceededError: 轮次 / 工具调用 / 耗时超限
            QualityEngineError: 模型调用失败、未提交或提交不合法
        """

        messages: list[ChatMessage] = [
            ChatMessage.system(SYSTEM_PROMPT),
            ChatMessage.user(build_user_message(task, facts, body_limit=self._body_limit)),
        ]
        tools = [*self._toolbox.schemas, submit_tool_schema()]
        self._llm.configure_tools(tools)

        turns = 0
        tool_calls = 0
        empty_turns = 0
        invalid_submissions = 0
        input_tokens = 0
        output_tokens = 0
        started = time.monotonic()
        model = str(getattr(self._llm, "model", "") or "")

        try:
            async with asyncio.timeout(budget.timeout_s):
                while turns < budget.max_turns:
                    turns += 1
                    response = await self._generate(messages)
                    usage = extract_token_usage(response)
                    if usage is not None:
                        input_tokens += usage.input_tokens or 0
                        output_tokens += usage.output_tokens or 0

                    # 保留适配器返回的原生元数据：Responses 推理模型下一轮必须重放
                    # ``responses_output``（含不透明推理项），否则多轮调用会失败。
                    messages.append(
                        ChatMessage.ai(
                            content_blocks=list(response.content_blocks),
                            metadata=dict(getattr(response, "response_metadata", None) or {}),
                        )
                    )
                    self._record(
                        {
                            "turn": turns,
                            "text": response.text[:2000],
                            "tool_calls": [call.name for call in response.tool_calls],
                        }
                    )
                    if on_event is not None:
                        on_event(
                            EngineEvent(
                                kind="turn",
                                detail=f"turn {turns}",
                                turns=turns,
                                tool_calls=tool_calls,
                            )
                        )

                    calls = response.tool_calls
                    if not calls:
                        empty_turns += 1
                        if empty_turns >= _MAX_EMPTY_TURNS:
                            raise QualityEngineError("模型未提交检查结论（连续空轮）")
                        messages.append(
                            ChatMessage.user("请用 submit_findings 提交六项结论，不要再解释。")
                        )
                        continue
                    empty_turns = 0

                    submitted: _Submission | None = None
                    for call in calls:
                        tool_calls += 1
                        if tool_calls > budget.max_tool_calls:
                            raise QualityBudgetExceededError(
                                f"工具调用超预算（上限 {budget.max_tool_calls}）"
                            )
                        if call.name == "submit_findings":
                            self._record(
                                {
                                    "turn": turns,
                                    "tool": "submit_findings",
                                    "arguments": _summarise_arguments(call.arguments),
                                }
                            )
                            try:
                                submitted = self._parse_submission(call.arguments)
                            except QualityEngineError as exc:
                                invalid_submissions += 1
                                if invalid_submissions >= _MAX_INVALID_SUBMISSIONS:
                                    raise
                                # 把校验错误回灌给模型，让它在预算内自我纠正；不终止任务。
                                messages.append(
                                    ChatMessage.tool(
                                        call.id,
                                        json.dumps(
                                            {"ok": False, "error": str(exc)},
                                            ensure_ascii=False,
                                        ),
                                        name=call.name,
                                        success=False,
                                        error=str(exc),
                                    )
                                )
                                continue
                            messages.append(
                                ChatMessage.tool(call.id, '{"ok": true}', name=call.name)
                            )
                            continue
                        result = self._toolbox.call(call.name, dict(call.arguments or {}))
                        messages.append(ChatMessage.tool(call.id, result, name=call.name))
                        self._record(
                            {
                                "turn": turns,
                                "tool": call.name,
                                "arguments": _safe_arguments(call.arguments),
                                "result": result[:2000],
                            }
                        )
                        if on_event is not None:
                            on_event(
                                EngineEvent(
                                    kind="tool",
                                    detail=f"{call.name} {_safe_arguments(call.arguments)}",
                                    turns=turns,
                                    tool_calls=tool_calls,
                                )
                            )
                    if submitted is not None:
                        duration_ms = int((time.monotonic() - started) * 1000)
                        return EngineOutcome(
                            items=[
                                StaticItem(
                                    id=item.id,
                                    name=item.id,
                                    severity=item.severity,
                                    status=item.status,
                                    detail=item.detail,
                                    location=item.location,
                                    evidence=list(item.evidence),
                                    suggestion=item.suggestion,
                                )
                                for item in submitted.items
                            ],
                            engine=EngineInfo(
                                kind="agent",
                                model=model,
                                prompt_version=self._prompt_version,
                                turns=turns,
                                tool_calls=tool_calls,
                                input_tokens=input_tokens,
                                output_tokens=output_tokens,
                                duration_ms=duration_ms,
                            ),
                        )
        except TimeoutError as exc:
            raise QualityBudgetExceededError(
                f"检查超时（上限 {budget.timeout_s}s）",
            ) from exc

        raise QualityBudgetExceededError(f"轮次超预算（上限 {budget.max_turns}）")

    async def _generate(self, messages: list[ChatMessage]) -> Any:
        """调用一次模型，把非本模块异常统一成引擎失败。"""

        try:
            return await self._llm.generate(messages)
        except QualityCheckError:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 适配器异常类型由 SDK 决定
            raise QualityEngineError(f"模型调用失败: {exc}") from exc

    def _parse_submission(self, arguments: dict[str, Any]) -> _Submission:
        """校验模型提交的参数。

        容忍两类常见偏差：枚举值大小写（``HIGH`` / ``Pass``），以及模型多塞的
        辅助字段（``name`` / ``reason`` 之类，报告只认 rubric 字段）。真正的结构
        错误会把 locator 与原因带上，便于模型自我纠正、也便于事后排查。
        """

        payload = dict(arguments or {})
        items = payload.get("items")
        if isinstance(items, list):
            payload["items"] = [_normalise_item(item) for item in items if isinstance(item, dict)]
        try:
            submission = _Submission.model_validate(payload)
        except ValidationError as exc:
            raise QualityEngineError(f"提交格式不合法: {_format_validation_errors(exc)}") from exc
        _check_submitted_ids(submission.items)
        return submission

    def _record(self, record: dict[str, Any]) -> None:
        """写一条轨迹（失败不影响检查）。"""

        if self._trajectory is None:
            return
        try:
            self._trajectory(record)
        except Exception:  # noqa: BLE001 - 轨迹是辅助信息
            return


_ITEM_FIELDS = frozenset(
    {"id", "severity", "status", "detail", "location", "evidence", "suggestion"}
)

_EXPECTED_IDS = tuple(spec.check_id for spec in SKILL_CHECKS)
"""rubric 的六项编号（S5 预留不在内）。"""


def _check_submitted_ids(items: list[_SubmissionItem]) -> None:
    """校验提交恰好覆盖 rubric 六项且不重复；否则回灌具体差异让模型重交。"""

    submitted = [item.id for item in items]
    missing = [check_id for check_id in _EXPECTED_IDS if check_id not in submitted]
    unexpected = sorted(set(submitted) - set(_EXPECTED_IDS))
    duplicated = sorted({item for item in submitted if submitted.count(item) > 1})
    if missing or unexpected or duplicated:
        details = []
        if missing:
            details.append(f"缺少 {missing}")
        if unexpected:
            details.append(f"多余 {unexpected}")
        if duplicated:
            details.append(f"重复 {duplicated}")
        raise QualityEngineError(
            "提交格式不合法: items 必须恰好包含 "
            f"{'/'.join(_EXPECTED_IDS)} 六项（{'；'.join(details)}）"
        )


def _normalise_item(item: dict[str, Any]) -> dict[str, Any]:
    """把单条结论收敛成 rubric 字段：去未知字段、枚举值小写化、evidence 转文本。"""

    normalised = {key: value for key, value in item.items() if key in _ITEM_FIELDS}
    for key in ("severity", "status"):
        value = normalised.get(key)
        if isinstance(value, str):
            normalised[key] = value.strip().lower()
    evidence = normalised.get("evidence")
    if isinstance(evidence, list):
        normalised["evidence"] = [str(entry) for entry in evidence]
    return normalised


def _format_validation_errors(exc: ValidationError) -> str:
    """把 pydantic 错误压成 ``字段: 原因`` 的短串（最多 3 条）。"""

    errors = exc.errors()
    parts = []
    for error in errors[:3]:
        location = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
        parts.append(f"{location}: {error.get('msg', 'invalid')}")
    if len(errors) > 3:
        parts.append(f"（共 {len(errors)} 处）")
    return "; ".join(parts)


def _summarise_arguments(arguments: dict[str, Any] | None) -> str:
    """把提交参数压成轨迹里的一行摘要。"""

    try:
        return json.dumps(arguments or {}, ensure_ascii=False)[:1500]
    except TypeError, ValueError:  # pragma: no cover - 参数来自 JSON，正常可序列化
        return repr(arguments)[:1500]


def _safe_arguments(arguments: dict[str, Any] | None) -> str:
    """把工具参数压成一个短摘要（轨迹与进度用）。"""

    if not arguments:
        return ""
    parts = []
    for key in ("path", "pattern"):
        value = arguments.get(key)
        if isinstance(value, str):
            parts.append(value[:120])
    return " ".join(parts)
