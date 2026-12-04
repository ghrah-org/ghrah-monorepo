# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""P2/P3/P10 提示词契约与同步模型适配器。

模型只返回文本；本模块负责组 prompt、解析 JSON 和把结果转成领域对象。真实
模型调用仍由 ``Completion`` 注入，不绑定具体 SDK。
"""

from __future__ import annotations

import json
from typing import Any

from ghrah.subject.evolution.core.domain.errors import (
    GoalDecisionError,
    GoalJudgeError,
    PromptError,
)
from ghrah.subject.evolution.core.domain.models import (
    GoalDecision,
    MemberExtraction,
    Outcome,
    Patch,
    RubricVerdict,
    SessionTrajectory,
)
from ghrah.subject.evolution.core.domain.ports import Completion, GoalJudge, MemberJudge, PatchJudge

__all__ = [
    "P0_SYSTEM_PROMPT",
    "P0Judge",
    "P1_SYSTEM_PROMPT",
    "P2_SYSTEM_PROMPT",
    "P3_SYSTEM_PROMPT",
    "P4_SYSTEM_PROMPT",
    "P5_SYSTEM_PROMPT",
    "P6_SYSTEM_PROMPT",
    "P7_SYSTEM_PROMPT",
    "P8_SYSTEM_PROMPT",
    "P10_SYSTEM_PROMPT",
    "P11_SYSTEM_PROMPT",
    "P12_SYSTEM_PROMPT",
    "ModelAuxJudge",
    "ModelMemberJudge",
    "ModelPatchJudge",
    "ModelPatchReducer",
    "ModelRubricJudge",
    "build_aux_user_prompt",
    "build_p0_user_prompt",
    "build_member_user_prompt",
    "build_patch_user_prompt",
    "build_reduce_user_prompt",
    "build_rubric_user_prompt",
    "parse_aux_payload",
    "parse_p0_decision",
    "parse_member_extraction",
    "parse_patch_proposals",
    "parse_reduced_patches",
    "parse_rubric_verdict",
]

P2_SYSTEM_PROMPT = """\
You are a failure-analysis agent for a skill package. You receive one failed session,
the target member's text, and the available evidence. You do NOT have ground truth
unless the evidence explicitly provides it (verifier result, user correction, downstream
receipt). Separate observed facts from hypotheses. Never claim a root cause you cannot
ground in an evidence turn.

Mandatory workflow:
1. Failure surface: state exactly what was rejected, wrong, or incomplete; cite evidence.
2. Trace to member behavior: locate the turn, tool call, or instruction that produced it.
3. Validate: if verifier/attestation evidence exists, check the diagnosis against it.
   If not, set verified_by="none" and do not claim causal proof.
4. If the evidence is insufficient, put the item in out_of_scope instead of guessing.

Return JSON only:
{
  "failure_causes": [
    {"title": "...", "content": "...", "evidence_turns": [3, 4],
     "confidence": "high|medium|low", "verified_by": "verifier|attestation|none"}
  ],
  "failure_memory": [
    {"title": "...", "content": "...", "evidence_turns": [3]}
  ],
  "out_of_scope": ["..."],
  "scope_note": "<=120 Chinese characters>"
}

Additional rules:
- failure_memory <= 3 items; generalize, do not restate the task.
- Only include a failure_memory item when `verified_by != none` or `confidence=high`;
  otherwise put it in out_of_scope. Do not turn a hypothesis into a lesson.
- Do not propose a patch here; another stage does that.
- Do not mention the user's identity, private data, or hidden labels.
- If there is no defensible cause, return an empty failure_causes and explain in scope_note.
"""

P3_SYSTEM_PROMPT = """\
You are an expert in success-pattern analysis for AI agent sessions. Given a successful
session (outcome=pass, evidence-backed), identify generalizable behavior patterns that
contributed to the correct result.

Requirements:
- Broad coverage: every effective behavior in the transcript must be covered by a pattern.
- Frequency awareness: patterns covering more turns come first; rare behaviors should be
  absorbed into the nearest broader pattern.
- Generalization: describe a mechanism, not a task-specific detail.
- Every pattern must cite evidence_turns.

Return JSON only:
{
  "lean_path": [{"turn": 3, "action": "..."}],
  "success_memory": [
    {"title": "...", "content": "...", "evidence_turns": [3, 4]}
  ],
  "novel_knowledge": [
    {"title": "...", "content": "...", "evidence_turns": [4]}
  ],
  "out_of_scope": ["..."]
}

Additional rules:
- success_memory <= 3 items.
- Do not praise; do not restate the final answer.
- Do not propose a patch here.
"""

P10_SYSTEM_PROMPT = """\
You are a skill patch author. You receive one problem cluster, its records, the member's
current text, and the member's scope. Propose a minimal patch that fixes this cluster
without rewriting the file. Use only anchors that appear verbatim exactly once in the
current file. Do not touch ability.yaml, scripts, or files outside the member directory.

Return JSON only:
{
  "reasoning": "<=200 Chinese characters>",
  "patches": [
    {"file": "SKILL.md", "op": "replace|insert_before|insert_after|create",
     "before": "exact anchor text (null for create)", "after": "replacement text",
     "rationale": "..."}
  ],
  "changelog_entries": ["..."]
}

Rules:
- One cluster per call; do not mix unrelated fixes.
- Minimal diff: do not restate the whole file.
- before must be unique; if no unique anchor exists, return an empty patches array and
  explain in reasoning.
- create is allowed only for references/*.md; before must be null, and the same patch set
  must include a SKILL.md edit that links to it. A new references/*.md without a link is
  invalid.
- No frontmatter changes, no ability.yaml, no scripts.
"""

P11_SYSTEM_PROMPT = """\
You are a skill edit coordinator. You receive multiple independently-proposed patches
that each suggest changes to the same skill member. Merge them into one coherent,
non-redundant patch.

Guidelines:
1. Deduplicate: when multiple patches propose the same or very similar edits, keep the
   best version (most specific, best worded).
2. Resolve conflicts: if patches propose contradictory edits to the same passage, choose
   the one with stronger justification or synthesize both into a better edit.
3. Preserve unique insights: include all unique, non-redundant edits.
4. Maintain conciseness: the merged patch must have <= the sum of unique edits across all
   input patches. Remove redundancy.
5. Ensure independence: no two edits may target overlapping `before` anchors or the same
   passage, even across different operations.
6. Atomic create/link pairs: a create for references/*.md and the SKILL.md edit that
   links to it are inseparable — keep both or drop both.

Prevalent pattern bias: when multiple patches independently propose similar edits
addressing the same class of failure or success, treat this recurrence as evidence of a
systematic property. Preserve such prevalent edits with higher priority and express them
as general principles rather than instance-specific fixes.

Return JSON only:
{
  "reasoning": "<=200 Chinese characters>",
  "merged": [
    {"file": "SKILL.md", "op": "replace|insert_before|insert_after|create",
     "before": "exact anchor (null for create)", "after": "merged text", "rationale": "..."}
  ],
  "rejected": [{"patch": {...}, "reason": "..."}]
}

Rules:
- Do not invent new edits that no input patch proposed.
- If two patches cannot be reconciled, keep the stronger one and reject the other with a
  reason.
"""

P12_SYSTEM_PROMPT = """\
You are an independent evaluator. You receive the user's request, the acceptance
criteria, the final answer/artifacts, and a transcript summary. Decide whether the output
satisfies the request. You must not read the evolved skill, its patch, or any outcome
label. Do not reward style, length, or confidence.

Rubric:
- completion: does the output cover every requested item?
- correctness: is the content factually and logically correct?
- format: does it follow the requested format?
- instruction_following: does it respect the stated constraints?

Return JSON only:
{
  "satisfies": true | false | null,
  "dimensions": {
    "completion": 0 | 1 | 2,
    "correctness": 0 | 1 | 2,
    "format": 0 | 1 | 2,
    "instruction_following": 0 | 1 | 2
  },
  "failure_mode": "incorrect|incomplete|rejected|unverified" | null,
  "confidence": "high|medium|low",
  "evidence_turns": [3, 5],
  "rationale": "<=200 Chinese characters>"
}

Rules:
- satisfies=null when the evidence is insufficient; do not guess.
- Rubric may come only from the user request and acceptance criteria.
- Never cite the skill text or the patch as a reason.
"""

P1_SYSTEM_PROMPT = """\
You are a member-adoption auditor. Decide from the transcript whether the target member
was actually loaded and adopted into the successful path, and whether it was sufficient.
Return JSON only:
{"adopted": true|false|null, "adoption_evidence_turns": [1],
 "sufficiency": "sufficient|partial|insufficient|unknown", "reason": "<=120 chars"}
"""
P4_SYSTEM_PROMPT = """\
You are a user-gold extractor. Extract only what the user explicitly stated as correct or
as a correction; keep the quote. Never invent gold from the assistant answer. Return JSON:
{"available": true|false, "quote": "...", "evidence_turns": [1],
 "claim_type": "correction|acceptance|constraint|unknown", "confidence": "high|medium|low"}
"""
P5_SYSTEM_PROMPT = """\
You are a member-scope auditor. Decide whether the task falls within the member's declared
scope; identify a declaration gap if the member should have covered it. Return JSON:
{"in_scope": true|false, "reason": "<=120 chars", "declaration_gap": "..."|null}
"""
P6_SYSTEM_PROMPT = """\
You are an assertion extractor. Extract only checkable assertions from the member text;
mark their type and source line. Do not turn soft advice into assertions. Return JSON:
{"assertions": [{"id": "a1", "type": "must|must_not|format|tool|state",
 "spec": "...", "source_line": 1, "kind": "explicit|derived"}]}
"""
P7_SYSTEM_PROMPT = """\
You are an evaluation explainer. Explain the baseline/candidate metric difference and the
first divergence turn. Do not rewrite metrics or make the decision. Return JSON:
{"compare_verdict": "fixed|regressed|unchanged|unknown",
 "result_quality": "good|bad|unknown", "process_issues": ["..."],
 "first_divergence_turn": 3|null, "reason": "<=200 chars"}
"""
P8_SYSTEM_PROMPT = """\
You are a problem clusterer. Cluster records by failure/success mechanism, not wording.
Return JSON:
{"clusters": [{"label": "...", "mechanism": "...", "record_ids": ["..."],
 "evidence_turns": [1], "representative": "..."}]}
"""

_AUX_SYSTEM = {
    "P1": P1_SYSTEM_PROMPT,
    "P4": P4_SYSTEM_PROMPT,
    "P5": P5_SYSTEM_PROMPT,
    "P6": P6_SYSTEM_PROMPT,
    "P7": P7_SYSTEM_PROMPT,
    "P8": P8_SYSTEM_PROMPT,
}
_AUX_KEYS = {
    "P1": ("adopted", "adoption_evidence_turns", "sufficiency", "reason"),
    "P4": ("available", "quote", "evidence_turns", "claim_type", "confidence"),
    "P5": ("in_scope", "reason", "declaration_gap"),
    "P6": ("assertions",),
    "P7": (
        "compare_verdict",
        "result_quality",
        "process_issues",
        "first_divergence_turn",
        "reason",
    ),
    "P8": ("clusters",),
}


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


def _transcript_payload(trajectory: SessionTrajectory) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for line in trajectory.transcript:
        item: dict[str, Any] = {
            "turn": line.turn,
            "role": line.role,
            "content": line.content,
        }
        if line.reasoning:
            item["reasoning"] = line.reasoning
        if line.tool_calls:
            item["tool_calls"] = [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in line.tool_calls
            ]
        if line.tool_name:
            item["tool_name"] = line.tool_name
        if line.data is not None:
            item["tool_result"] = line.data
        lines.append(item)
    return lines


def build_member_user_prompt(
    trajectory: SessionTrajectory,
    member_text: str,
    outcome: Outcome,
    *,
    role: str,
) -> str:
    """构造 P2/P3 user 输入；失败与成功共用结构，角色由 system prompt 区分。"""
    if role not in {"failure", "success"}:
        raise PromptError(f"未知成员分析角色: {role}")
    payload = {
        "traj_id": trajectory.traj_id,
        "session_id": trajectory.session_id,
        "task_summary": trajectory.task_summary,
        "outcome": {
            "status": outcome.status,
            "basis": outcome.basis,
            "confidence": outcome.confidence,
            "failure_mode": outcome.failure_mode,
            "evidence": list(outcome.evidence),
        },
        "segments": [
            {"index": segment.index, "start_turn": segment.start_turn, "end_turn": segment.end_turn}
            for segment in trajectory.segments
        ],
        "transcript": _transcript_payload(trajectory),
        "member_text": member_text[:12000],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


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


def build_patch_user_prompt(
    member_key: str,
    member_text: str,
    records: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> str:
    """构造 P10 user 输入。"""
    payload = {
        "member_key": member_key,
        "member_text": member_text[:12000],
        "records": list(records),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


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


class ModelMemberJudge(MemberJudge):
    """用注入的 ``Completion`` 实现 P2/P3 的同步适配器。"""

    def __init__(
        self,
        completion: Completion,
        *,
        model: str | None = None,
        p2_version: str = "P2-v1",
        p3_version: str = "P3-v1",
    ) -> None:
        self._completion = completion
        self._model = model
        self._versions = {"failure": p2_version, "success": p3_version}

    def _analyze(
        self,
        trajectory: SessionTrajectory,
        member_text: str,
        outcome: Outcome,
        role: str,
    ) -> MemberExtraction:
        system = P2_SYSTEM_PROMPT if role == "failure" else P3_SYSTEM_PROMPT
        user = build_member_user_prompt(trajectory, member_text, outcome, role=role)
        try:
            raw = self._completion.complete(system, user)
        except Exception as exc:
            raise GoalJudgeError(f"P2/P3 完成器失败: {exc}") from exc
        return parse_member_extraction(raw, role=role)

    def analyze_failure(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        outcome: Outcome,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """调用 P2；``member_text`` 由调用方补充。"""
        return self._analyze(trajectory, member_text, outcome, "failure")

    def analyze_success(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        outcome: Outcome,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """调用 P3；``member_text`` 由调用方补充。"""
        return self._analyze(trajectory, member_text, outcome, "success")


class ModelPatchJudge(PatchJudge):
    """用注入的 ``Completion`` 实现 P10 的同步适配器。"""

    def __init__(self, completion: Completion, *, model: str | None = None) -> None:
        self._completion = completion
        self._model = model

    def propose(
        self,
        member_key: str,
        member_text: str,
        records: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    ) -> tuple[Patch, ...]:
        """调用 P10 并解析补丁。"""
        user = build_patch_user_prompt(member_key, member_text, records)
        try:
            raw = self._completion.complete(P10_SYSTEM_PROMPT, user)
        except Exception as exc:
            raise PromptError(f"P10 完成器失败: {exc}") from exc
        return parse_patch_proposals(raw)


def build_reduce_user_prompt(
    member_key: str,
    patches: tuple[Patch, ...] | list[Patch],
) -> str:
    """构造 P11 user 输入。"""
    payload = {
        "member_key": member_key,
        "patches": [
            {
                "file": patch.file,
                "op": patch.op,
                "before": patch.before,
                "after": patch.after,
                "rationale": patch.rationale,
            }
            for patch in patches
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_reduced_patches(raw: str) -> tuple[Patch, ...]:
    """解析 P11 的 ``merged``；复用 P10 的单补丁校验。"""
    data = _json_object(raw)
    merged = data.get("merged")
    if not isinstance(merged, list):
        raise PromptError("merged 必须是数组")
    return parse_patch_proposals(json.dumps({"patches": merged}, ensure_ascii=False))


class ModelPatchReducer:
    """用注入的 ``Completion`` 实现 P11 的同步适配器。"""

    def __init__(self, completion: Completion, *, model: str | None = None) -> None:
        self._completion = completion
        self._model = model

    def reduce(
        self,
        member_key: str,
        patches: tuple[Patch, ...] | list[Patch],
    ) -> tuple[Patch, ...]:
        """合并多个补丁提案。"""
        user = build_reduce_user_prompt(member_key, patches)
        try:
            raw = self._completion.complete(P11_SYSTEM_PROMPT, user)
        except Exception as exc:
            raise PromptError(f"P11 完成器失败: {exc}") from exc
        return parse_reduced_patches(raw)


def build_rubric_user_prompt(
    request: str,
    acceptance_criteria: list[str] | tuple[str, ...],
    output: str,
    transcript_summary: str,
) -> str:
    """构造 P12 user 输入；不传 skill 正文或 outcome。"""
    payload = {
        "request": request,
        "acceptance_criteria": list(acceptance_criteria),
        "output": output,
        "transcript_summary": transcript_summary,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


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


def build_aux_user_prompt(kind: str, payload: dict[str, Any]) -> str:
    """P1/P4/P5/P6/P7/P8 共用 user 模板：一个 JSON 输入。"""
    if kind not in _AUX_SYSTEM:
        raise PromptError(f"未知辅助提示词: {kind}")
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_aux_payload(kind: str, raw: str) -> dict[str, Any]:
    """解析 P1/P4/P5/P6/P7/P8 输出，只校验顶层键。"""
    keys = _AUX_KEYS.get(kind)
    if keys is None:
        raise PromptError(f"未知辅助提示词: {kind}")
    data = _json_object(raw)
    missing = [key for key in keys if key not in data]
    if missing:
        raise PromptError(f"{kind} 缺少字段: {', '.join(missing)}")
    return data


class ModelAuxJudge:
    """P1/P4/P5/P6/P7/P8 的统一同步适配器。"""

    def __init__(self, completion: Completion, *, model: str | None = None) -> None:
        self._completion = completion
        self._model = model

    def judge(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        """调用指定辅助提示词并解析。"""
        system = _AUX_SYSTEM.get(kind)
        if system is None:
            raise PromptError(f"未知辅助提示词: {kind}")
        try:
            raw = self._completion.complete(system, build_aux_user_prompt(kind, payload))
        except Exception as exc:
            raise PromptError(f"{kind} 完成器失败: {exc}") from exc
        return parse_aux_payload(kind, raw)

    def adopt(self, payload: dict[str, Any]) -> dict[str, Any]:
        """P1 采纳与自足审计。"""
        return self.judge("P1", payload)

    def user_gold(self, payload: dict[str, Any]) -> dict[str, Any]:
        """P4 user_gold 抽取。"""
        return self.judge("P4", payload)

    def scope(self, payload: dict[str, Any]) -> dict[str, Any]:
        """P5 适用范围审计。"""
        return self.judge("P5", payload)

    def assertions(self, payload: dict[str, Any]) -> dict[str, Any]:
        """P6 断言提取。"""
        return self.judge("P6", payload)

    def explain(self, payload: dict[str, Any]) -> dict[str, Any]:
        """P7 评测解释。"""
        return self.judge("P7", payload)

    def clusters(self, payload: dict[str, Any]) -> dict[str, Any]:
        """P8 聚类。"""
        return self.judge("P8", payload)


class ModelRubricJudge:
    """用注入的 ``Completion`` 实现 P12；结果只作 T4 审计。"""

    def __init__(self, completion: Completion, *, model: str | None = None) -> None:
        self._completion = completion
        self._model = model

    def judge(
        self,
        request: str,
        acceptance_criteria: list[str] | tuple[str, ...],
        output: str,
        transcript_summary: str = "",
    ) -> RubricVerdict:
        """调用 P12 并解析评判。"""
        user = build_rubric_user_prompt(request, acceptance_criteria, output, transcript_summary)
        try:
            raw = self._completion.complete(P12_SYSTEM_PROMPT, user)
        except Exception as exc:
            raise PromptError(f"P12 完成器失败: {exc}") from exc
        return parse_rubric_verdict(raw)


P0_SYSTEM_PROMPT = """\
You are a session triage analyst for an agent-skill evolution system. You receive one
complete multi-turn session between a user and an agent. Decide whether the session
contains a real user task, and if so, state its main goal. Read the entire session, not
only the first user turn. Do not judge answer quality. Do not use outcome labels.

Rules:
- Greetings, capability questions, and meta questions are not tasks by themselves.
- If the session contains small talk followed by a real task, relevant=true and
  main_goal must be the real task, not the opening small talk.
- If the session contains only greetings, capability questions, tests, or aborted turns,
  relevant=false and reason must explain which case it is.
- If there are multiple independent requests, choose the dominant one; do not invent a
  second outcome.
- task_type must be one of: retrieval, generation, analysis, operation, qa, other.
- confidence is high only when the session is unambiguous. medium/low means the caller
  must keep the session for review, not exclude it.
- evidence_turns must point to the user turns that establish the task.

Return JSON only:
{
  "relevant": true | false,
  "main_goal": "<=120 Chinese characters>",
  "task_type": "retrieval|generation|analysis|operation|qa|other",
  "confidence": "high|medium|low",
  "reason": "no_task|small_talk|meta_question|system_test|aborted|other" | null,
  "evidence_turns": [1, 3],
  "rationale": "<=200 Chinese characters>"
}
"""


def _final_answers(trajectory: SessionTrajectory) -> list[dict[str, Any]]:
    answers: list[dict[str, Any]] = []
    for segment in trajectory.segments:
        match = [
            line
            for line in trajectory.transcript
            if line.role == "assistant"
            and segment.start_turn <= line.turn <= segment.end_turn
            and line.content.strip()
        ]
        if match:
            answers.append(
                {
                    "segment": segment.index,
                    "turn": match[-1].turn,
                    "content": match[-1].content,
                }
            )
    return answers


def build_p0_user_prompt(trajectory: SessionTrajectory) -> str:
    """把轨迹压缩成 P0 需要的会话视图，不发送完整工具输出。"""
    payload = {
        "session_id": trajectory.session_id,
        "task_summary": trajectory.task_summary,
        "segments": [
            {
                "index": segment.index,
                "start_turn": segment.start_turn,
                "end_turn": segment.end_turn,
                "kind": segment.kind,
                "message_id": segment.message_id,
            }
            for segment in trajectory.segments
        ],
        "user_turns": [
            {"turn": line.turn, "content": line.content}
            for line in trajectory.transcript
            if line.role == "user"
        ],
        "final_answers": _final_answers(trajectory),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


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


class P0Judge(GoalJudge):
    """用注入的 ``Completion`` 调用 P0 的同步适配器。"""

    def __init__(
        self,
        completion: Completion,
        *,
        model: str | None = None,
        prompt_version: str = "P0-v1",
    ) -> None:
        self._completion = completion
        self._model = model
        self._prompt_version = prompt_version

    def judge(self, trajectory: SessionTrajectory) -> GoalDecision:
        """组装 P0 输入、调用完成器并解析；失败统一转为端口异常。"""
        user = build_p0_user_prompt(trajectory)
        try:
            raw = self._completion.complete(P0_SYSTEM_PROMPT, user)
        except GoalJudgeError:
            raise
        except Exception as exc:  # noqa: BLE001 - 端口边界需要统一异常
            raise GoalJudgeError(f"P0 完成器失败: {exc}") from exc
        return parse_p0_decision(
            raw,
            model=self._model,
            prompt_version=self._prompt_version,
        )
