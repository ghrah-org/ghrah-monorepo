# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""检查结论的提交模型与校验辅助（agent 引擎专用，不参与工具执行）。"""

from __future__ import annotations

import json
from typing import Any

from ghrah.subject.quality.checks import SKILL_CHECKS
from ghrah.subject.quality.errors import QualityEngineError
from ghrah.subject.quality.models import ItemStatus, Severity
from pydantic import BaseModel, ConfigDict, ValidationError

__all__ = [
    "_Submission",
    "_SubmissionItem",
    "_check_submitted_ids",
    "_format_validation_errors",
    "_normalise_item",
    "_safe_arguments",
    "_summarise_arguments",
]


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
