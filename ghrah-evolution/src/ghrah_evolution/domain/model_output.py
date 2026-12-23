"""受管模型提议的受限输出契约：严格解析 JSON，不执行模型给出的任何指令或文本。"""

from __future__ import annotations

import json
import re
from typing import Any

PROMPT_VERSION = "propose.v1"
PROPOSAL_SCHEMA_NAME = "evolution_proposals_v1"
MAX_MODEL_OUTPUT_BYTES = 131072
_KEY_RE = re.compile(r"^[a-z0-9_-]{1,24}$")

_OPERATION_SCHEMA: dict[str, Any] = {
    "oneOf": [
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["op", "value"],
            "properties": {
                "op": {"const": "set_description"},
                "value": {"type": "string", "minLength": 1, "maxLength": 1024},
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["op", "items"],
            "properties": {
                "op": {"const": "append_guidance"},
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
        },
    ]
}

PROPOSAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["proposals"],
    "properties": {
        "proposals": {
            "type": "array",
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "diagnosis", "evidence_seqs", "changes"],
                "properties": {
                    "key": {"type": "string", "pattern": "^[a-z0-9_-]{1,24}$"},
                    "diagnosis": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "evidence_seqs": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 12,
                        "items": {"type": "integer", "minimum": 1},
                    },
                    "changes": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 2,
                        "items": _OPERATION_SCHEMA,
                    },
                },
            },
        }
    },
}


class ProposalOutputError(Exception):
    """模型输出不是合法 JSON、不符合契约或引用未知证据；调用方应显式降级。"""


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _object(value: Any, keys: set[str], message: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ProposalOutputError(message)
    return value


def _text(value: Any, *, high: int, message: str) -> str:
    """要求去首尾空白后仍非空的有界文本，并返回归一化文本。"""
    if not isinstance(value, str):
        raise ProposalOutputError(message)
    normalized = value.strip()
    if not normalized or len(normalized) > high:
        raise ProposalOutputError(message)
    return normalized


def _changes(raw_changes: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_changes, list) or not 1 <= len(raw_changes) <= 2:
        raise ProposalOutputError("changes 必须包含一至两个操作")
    operations: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for change in raw_changes:
        if not isinstance(change, dict) or change.get("op") not in (
            "set_description",
            "append_guidance",
        ):
            raise ProposalOutputError("只允许 set_description 与 append_guidance 两种操作")
        operation = change["op"]
        if operation in operations:
            raise ProposalOutputError("同一草稿不得重复操作")
        operations.add(operation)
        if operation == "set_description":
            item = _object(change, {"op", "value"}, "set_description 只允许 op 与 value")
            value = _text(item["value"], high=1024, message="description 超出范围")
            normalized.append({"op": operation, "value": value})
        else:
            item = _object(change, {"op", "items"}, "append_guidance 只允许 op 与 items")
            raw_items = item["items"]
            if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 5:
                raise ProposalOutputError("guidance 必须包含 1 到 5 条")
            items: list[str] = []
            for raw in raw_items:
                if not isinstance(raw, str) or "\n" in raw or "\r" in raw:
                    raise ProposalOutputError("guidance 每项必须是单行文本")
                items.append(_text(raw, high=200, message="guidance 每项超出范围"))
            if sum(len(entry) for entry in items) > 1200:
                raise ProposalOutputError("guidance 合计不得超过 1200 字符")
            normalized.append({"op": operation, "items": items})
    return normalized


def parse_model_proposals(
    output_text: str,
    *,
    allowed_seqs: set[int],
    generator: str,
) -> list[dict[str, Any]]:
    """严格验证模型原始输出并转为候选提议；任意字段无效则整份拒绝。"""
    if not isinstance(output_text, str) or not output_text.strip():
        raise ProposalOutputError("模型输出为空")
    if len(output_text.encode("utf-8")) > MAX_MODEL_OUTPUT_BYTES:
        raise ProposalOutputError("模型输出超过硬字节预算")
    try:
        raw = json.loads(output_text, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProposalOutputError("模型输出不是无重复键的合法 JSON") from exc
    root = _object(raw, {"proposals"}, "模型输出只允许 proposals")
    raw_proposals = root["proposals"]
    if not isinstance(raw_proposals, list) or len(raw_proposals) > 3:
        raise ProposalOutputError("proposals 必须是最多三条的数组")
    proposals: list[dict[str, Any]] = []
    keys: set[str] = set()
    for item in raw_proposals:
        proposal = _object(
            item,
            {"key", "diagnosis", "evidence_seqs", "changes"},
            "每条提议只允许 key、diagnosis、evidence_seqs 与 changes",
        )
        key = proposal["key"]
        if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
            raise ProposalOutputError("key 不符合命名规则")
        if key in keys:
            raise ProposalOutputError("同响应内 key 必须唯一")
        keys.add(key)
        diagnosis = _text(proposal["diagnosis"], high=2000, message="diagnosis 超出范围")
        seqs = proposal["evidence_seqs"]
        if not isinstance(seqs, list) or not 1 <= len(seqs) <= 12:
            raise ProposalOutputError("evidence_seqs 必须包含 1 到 12 个证据序号")
        normalized_seqs: list[int] = []
        for seq in seqs:
            if isinstance(seq, bool) or not isinstance(seq, int) or seq not in allowed_seqs:
                raise ProposalOutputError("提议引用了未提供给模型的证据序号")
            if seq in normalized_seqs:
                raise ProposalOutputError("evidence_seqs 不得重复")
            normalized_seqs.append(seq)
        proposals.append(
            {
                "key": key,
                "generator": generator,
                "diagnosis": diagnosis,
                "evidence_seqs": normalized_seqs,
                "draft": {"changes": _changes(proposal["changes"])},
            }
        )
    return proposals
