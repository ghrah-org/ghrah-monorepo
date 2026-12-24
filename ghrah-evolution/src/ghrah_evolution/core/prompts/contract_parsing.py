# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""模型输出 JSON 提取与各阶段解析器。

解析器保持纯函数；``contracts`` 重新导出这些名字，并供同步模型适配器调用。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from ghrah_evolution.core.domain.errors import GoalDecisionError, PromptError
from ghrah_evolution.core.domain.models import (
    GoalDecision,
    Label,
    MemberExtraction,
    Patch,
    RubricVerdict,
)

__all__ = [
    "parse_label_decisions",
    "parse_member_extraction",
    "parse_p0_decision",
    "parse_patch_proposals",
    "parse_reduced_patches",
    "parse_rubric_verdict",
]


def _strip_fence(raw: str) -> str:
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _json_object(raw: str) -> dict[str, Any]:
    text = _strip_fence(raw)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise PromptError("模型输出中没有 JSON 对象")
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise PromptError(f"模型 JSON 解析失败: {exc}") from exc
    if not isinstance(value, dict):
        raise PromptError("模型输出不是 JSON 对象")
    return value


def _json_array(raw: str) -> list[Any]:
    """从模型输出里截出第一个 ``[...]`` 并按 JSON 数组解析。

    模型偶尔会在数组前后加解释或 Markdown 围栏，因此先去掉围栏、再取最外层
    方括号；取不到或类型不是数组都按非法输出处理。
    """
    text = _strip_fence(raw)
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        raise PromptError("模型输出中没有 JSON 数组")
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise PromptError(f"模型 JSON 解析失败: {exc}") from exc
    if not isinstance(value, list):
        raise PromptError("模型输出不是 JSON 数组")
    return value


def parse_label_decisions(
    raw: str,
    *,
    expected_ids: Sequence[str] | None = None,
) -> dict[str, Label]:
    """解析模型返回的 JSON 列表；unknown 直接丢弃，只保留 pass/fail。

    ``expected_ids`` 用于防止模型串批：只接受当前批次里的 traj_id，其他 id 忽略。
    模型仍返回 unknown 的条目也忽略，最终由调用方决定是否丢弃整条轨迹。
    """
    # 只认当前批次的 id；None 表示不做限制（主要给单测/手工调用用）。
    allowed = set(expected_ids) if expected_ids is not None else None
    labels: dict[str, Label] = {}
    for item in _json_array(raw):
        if not isinstance(item, dict):
            raise PromptError("label 元素必须是 JSON 对象")
        traj_id = str(item.get("traj_id", "")).strip()
        status = str(item.get("status", "")).strip().lower()
        confidence = str(item.get("confidence", "medium")).strip().lower()
        reason = str(item.get("reason", "")).strip()
        if not traj_id:
            raise PromptError("label.traj_id 不能为空")
        if status not in {"pass", "fail", "unknown"}:
            raise PromptError(f"未知 label.status: {status}")
        if confidence not in {"high", "medium", "low"}:
            raise PromptError(f"未知 label.confidence: {confidence}")
        # 不是本批返回的 id：忽略，避免把别的批结果合并进来。
        if allowed is not None and traj_id not in allowed:
            continue
        # 模型仍判不出：本条丢弃，不写进最终 records。
        if status == "unknown":
            continue
        evidence: dict[str, Any] = {"kind": "model", "ref": "label_classifier"}
        if reason:
            evidence["reason"] = reason[:300]
        labels[traj_id] = Label(
            status=status,
            basis="model",
            confidence=confidence,
            failure_mode="rejected" if status == "fail" else None,
            state="provisional",
            evidence=(evidence,),
        )
    return labels


def _items(value: Any, *, name: str) -> tuple[dict[str, Any], ...]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise PromptError(f"{name} 必须是对象数组")
    return tuple(value)


def parse_member_extraction(raw: str, *, role: str) -> MemberExtraction:
    """解析 P2/P3 输出；字段缺失或类型错误一律拒绝。"""
    data = _json_object(raw)
    out_of_scope = data.get("out_of_scope", [])
    valid_out_of_scope = isinstance(out_of_scope, list) and all(
        isinstance(item, str) for item in out_of_scope
    )
    if not valid_out_of_scope:
        raise PromptError("out_of_scope 必须是字符串数组")
    scope_note = data.get("scope_note", "")
    if not isinstance(scope_note, str):
        raise PromptError("scope_note 必须是字符串")
    if role == "failure":
        return MemberExtraction(
            role="failure",
            failure_causes=_items(data.get("failure_causes", []), name="failure_causes"),
            failure_memory=_items(data.get("failure_memory", []), name="failure_memory"),
            out_of_scope=tuple(out_of_scope),
            scope_note=scope_note,
        )
    if role == "success":
        return MemberExtraction(
            role="success",
            lean_path=_items(data.get("lean_path", []), name="lean_path"),
            success_memory=_items(data.get("success_memory", []), name="success_memory"),
            novel_knowledge=_items(data.get("novel_knowledge", []), name="novel_knowledge"),
            out_of_scope=tuple(out_of_scope),
            scope_note=scope_note,
        )
    raise PromptError(f"未知成员分析角色: {role}")


def _validate_patch_file(file: str) -> None:
    if file == "SKILL.md":
        return
    if file.startswith("references/") and file.endswith(".md") and ".." not in file:
        return
    raise PromptError(f"补丁文件不允许: {file}")


def parse_patch_proposals(raw: str) -> tuple[Patch, ...]:
    """解析 P10 输出并校验文件范围、操作和锚点形状。"""
    data = _json_object(raw)
    patches = data.get("patches", [])
    if not isinstance(patches, list):
        raise PromptError("patches 必须是数组")
    result: list[Patch] = []
    for item in patches:
        if not isinstance(item, dict):
            raise PromptError("patch 元素必须是对象")
        file = item.get("file")
        op = item.get("op")
        before = item.get("before")
        after = item.get("after")
        rationale = item.get("rationale", "")
        if not isinstance(file, str) or not isinstance(op, str):
            raise PromptError("patch.file/op 必须是字符串")
        _validate_patch_file(file)
        if op not in {"replace", "insert_before", "insert_after", "create"}:
            raise PromptError(f"未知补丁操作: {op}")
        if not isinstance(after, str):
            raise PromptError("patch.after 必须是字符串")
        if op == "create":
            if before is not None:
                raise PromptError("create 的 before 必须为 null")
        elif not isinstance(before, str) or not before:
            raise PromptError("替换/插入补丁必须有 before")
        if not isinstance(rationale, str):
            raise PromptError("patch.rationale 必须是字符串")
        result.append(Patch(file=file, op=op, before=before, after=after, rationale=rationale))
    creates = [patch for patch in result if patch.op == "create"]
    if creates and not any(patch.op != "create" and patch.file == "SKILL.md" for patch in result):
        raise PromptError("create references/*.md 必须同时有 SKILL.md 链接修改")
    return tuple(result)


def parse_reduced_patches(raw: str) -> tuple[Patch, ...]:
    """解析 P11 的 ``merged``；复用 P10 的单补丁校验。"""
    data = _json_object(raw)
    merged = data.get("merged")
    if not isinstance(merged, list):
        raise PromptError("merged 必须是数组")
    return parse_patch_proposals(json.dumps({"patches": merged}, ensure_ascii=False))


def parse_rubric_verdict(raw: str) -> RubricVerdict:
    """解析 P12 输出；非法类型即拒绝。"""
    data = _json_object(raw)
    satisfies = data.get("satisfies")
    if satisfies is not None and not isinstance(satisfies, bool):
        raise PromptError("satisfies 必须是 bool 或 null")
    dimensions = data.get("dimensions")
    expected = {"completion", "correctness", "format", "instruction_following"}
    if not isinstance(dimensions, dict) or set(dimensions) != expected:
        raise PromptError("dimensions 必须包含四个维度")
    if any(not isinstance(value, int) or value not in {0, 1, 2} for value in dimensions.values()):
        raise PromptError("dimensions 值必须是 0/1/2")
    confidence = data.get("confidence")
    if confidence not in {"high", "medium", "low"}:
        raise PromptError("confidence 非法")
    failure_mode = data.get("failure_mode")
    if failure_mode not in {None, "incorrect", "incomplete", "rejected", "unverified"}:
        raise PromptError("failure_mode 非法")
    evidence_turns = data.get("evidence_turns", [])
    if not isinstance(evidence_turns, list) or any(
        not isinstance(turn, int) for turn in evidence_turns
    ):
        raise PromptError("evidence_turns 必须是整数数组")
    rationale = data.get("rationale", "")
    if not isinstance(rationale, str):
        raise PromptError("rationale 必须是字符串")
    return RubricVerdict(
        satisfies=satisfies,
        dimensions={str(key): int(value) for key, value in dimensions.items()},
        confidence=confidence,
        failure_mode=failure_mode,
        evidence_turns=tuple(evidence_turns),
        rationale=rationale,
    )


def _normalize_model_clusters(
    member_key: str,
    raw_clusters: Sequence[Any],
    records: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """把 P8 的原始 cluster 输出收敛成内部结构。

    模型可能返回不存在的 record id、重复 id 或重复 cluster；这里按“首次出现”
    去重。未被分配到的 records 由调用方用确定性 fallback 补齐，避免 P10 漏看。
    """
    valid_ids = {
        str(record.get("record_id")) for record in records if record.get("record_id") is not None
    }
    seen_ids: set[str] = set()
    seen_cluster_ids: set[str] = set()
    clusters: list[dict[str, Any]] = []
    for index, item in enumerate(raw_clusters):
        if not isinstance(item, Mapping):
            continue
        raw_ids = item.get("record_ids")
        if not isinstance(raw_ids, list):
            continue
        record_ids: list[str] = []
        for raw_id in raw_ids:
            record_id = str(raw_id)
            if record_id in valid_ids and record_id not in seen_ids:
                seen_ids.add(record_id)
                record_ids.append(record_id)
        if not record_ids:
            continue
        title = str(item.get("label") or item.get("title") or f"cluster {index + 1}")
        mechanism = str(item.get("mechanism") or title)
        base_cluster_id = str(item.get("cluster_id") or f"cluster-{index + 1}")
        cluster_id = base_cluster_id
        suffix = 2
        while cluster_id in seen_cluster_ids:
            cluster_id = f"{base_cluster_id}-{suffix}"
            suffix += 1
        seen_cluster_ids.add(cluster_id)
        evidence_turns = item.get("evidence_turns")
        turns = (
            [int(turn) for turn in evidence_turns if isinstance(turn, int)]
            if isinstance(evidence_turns, list)
            else []
        )
        clusters.append(
            {
                "cluster_id": cluster_id,
                "member_key": member_key,
                "title": title,
                "mechanism": mechanism,
                "count": len(record_ids),
                "record_ids": record_ids,
                "evidence_turns": turns,
                "representative": str(item.get("representative") or ""),
                "basis": "model",
            }
        )
    return clusters


def parse_p0_decision(
    raw: str,
    *,
    model: str | None = None,
    prompt_version: str = "P0-v1",
) -> GoalDecision:
    """解析 P0 原始输出；不做宽松猜测，非法即抛 ``GoalDecisionError``。"""
    text = _strip_fence(raw)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise GoalDecisionError("P0 输出中没有 JSON 对象")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise GoalDecisionError(f"P0 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise GoalDecisionError("P0 输出不是 JSON 对象")
    required = ("relevant", "main_goal", "task_type", "confidence")
    missing = [key for key in required if key not in data]
    if missing:
        raise GoalDecisionError(f"P0 缺少字段: {', '.join(missing)}")
    relevant = data["relevant"]
    main_goal = data["main_goal"]
    task_type = data["task_type"]
    confidence = data["confidence"]
    reason = data.get("reason")
    rationale = data.get("rationale", "")
    evidence_turns = data.get("evidence_turns", [])
    if not isinstance(relevant, bool):
        raise GoalDecisionError("P0 relevant 不是 bool")
    if not isinstance(main_goal, str):
        raise GoalDecisionError("P0 main_goal 不是字符串")
    if not isinstance(task_type, str):
        raise GoalDecisionError("P0 task_type 不是字符串")
    if not isinstance(confidence, str):
        raise GoalDecisionError("P0 confidence 不是字符串")
    if reason is not None and not isinstance(reason, str):
        raise GoalDecisionError("P0 reason 不是字符串或 null")
    if not isinstance(rationale, str):
        raise GoalDecisionError("P0 rationale 不是字符串")
    if not isinstance(evidence_turns, list) or any(
        not isinstance(turn, int) for turn in evidence_turns
    ):
        raise GoalDecisionError("P0 evidence_turns 不是整数数组")
    return GoalDecision(
        relevant=relevant,
        main_goal=main_goal,
        task_type=task_type,
        confidence=confidence,
        reason=reason,
        evidence_turns=tuple(evidence_turns),
        rationale=rationale,
        model=model,
        prompt_version=prompt_version,
    )
