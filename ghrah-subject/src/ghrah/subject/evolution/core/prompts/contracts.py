# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""P2/P3/P10 提示词契约与同步模型适配器。

模型只返回文本；本模块负责组 prompt、解析 JSON 和把结果转成领域对象。真实
模型调用仍由 ``Completion`` 注入，不绑定具体 SDK。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from ghrah.subject.evolution.core.domain.errors import (
    GoalDecisionError,
    GoalJudgeError,
    LabelJudgeError,
    PromptError,
)
from ghrah.subject.evolution.core.domain.models import (
    GoalDecision,
    Label,
    MemberExtraction,
    Patch,
    RubricVerdict,
    SessionTrajectory,
)
from ghrah.subject.evolution.core.domain.ports import (
    ClusterJudge,
    Completion,
    GoalJudge,
    LabelJudge,
    MemberJudge,
    PatchJudge,
    PatchReducer,
)
from ghrah.subject.evolution.core.progress import progress
from ghrah.subject.evolution.core.prompts.session_view import compact_answer

__all__ = [
    "LABEL_SYSTEM_PROMPT",
    "P0_SYSTEM_PROMPT",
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
    "ModelClusterJudge",
    "ModelLabelJudge",
    "ModelMemberJudge",
    "ModelPatchJudge",
    "ModelPatchReducer",
    "ModelRubricJudge",
    "P0Judge",
    "build_aux_user_prompt",
    "build_label_messages",
    "build_member_user_prompt",
    "build_p0_messages",
    "build_patch_user_prompt",
    "build_reduce_user_prompt",
    "build_rubric_user_prompt",
    "estimate_tokens",
    "parse_aux_payload",
    "parse_label_decisions",
    "parse_member_extraction",
    "parse_p0_decision",
    "parse_patch_proposals",
    "parse_reduced_patches",
    "parse_rubric_verdict",
    "plan_label_batches",
]

P2_SYSTEM_PROMPT = """\
You are a failure-analysis agent for a skill package. You receive one failed session,
the target member's text, and the available evidence. You do NOT have ground truth
unless the evidence explicitly provides it (verifier result, user correction, downstream
receipt). Separate observed facts from hypotheses. Never claim a root cause you cannot
ground in an evidence turn.

Input is normalized plain text, not JSON: <member_analysis> contains <label> (a hint, not
ground truth), <member_text>, and <agent_log>. The log uses
## [turn N] USER|APP CONTEXT|EVENT|ASSISTANT sections; tool calls are
[tool_call] name(arg=value, ...), and tool results are [tool result omitted: name].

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
session (label=pass, evidence-backed), identify generalizable behavior patterns that
contributed to the correct result.

Input is normalized plain text, not JSON: <member_analysis> contains <label> (a hint, not
ground truth), <member_text>, and <agent_log>. The log uses
## [turn N] USER|APP CONTEXT|EVENT|ASSISTANT sections; tool calls are
[tool_call] name(arg=value, ...), and tool results are [tool result omitted: name].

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
satisfies the request. You must not read the evolved skill, its patch, or any label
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
Every input record id must appear in exactly one cluster; do not invent ids and do not
drop records. Records with the same underlying mechanism belong together even if their
titles differ. Return JSON:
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


_LABEL_TOKEN_BUDGET = 20000


def estimate_tokens(text: str) -> int:
    """粗略估算 token 数：CJK 约 1 字/token，其余约 4 字符/token。"""
    if not text:
        return 0
    cjk = sum(
        1
        for char in text
        if "\u3400" <= char <= "\u4dbf"
        or "\u4e00" <= char <= "\u9fff"
        or "\uf900" <= char <= "\ufaff"
    )
    other = len(text) - cjk
    return cjk + max(1, (other + 3) // 4)


def _label_log_text(trajectory: SessionTrajectory) -> str:
    """label 判定用的清洗后日志正文；切分 token 也按这份正文计算。"""
    return _render_agent_log(trajectory) or "(empty log)"


def _label_trajectory_text(trajectory: SessionTrajectory) -> str:
    """把一条轨迹渲染成与目标判定共用同一套文本日志。

    不再发送完整 transcript JSON：用户可见文本、助手回复会被压缩，工具调用保留
    完整实参、工具结果只留占位符。``traj_id`` 放在外层包裹上，模型用它回填结果；
    日志本体就是 P0 里看到的 ``<agent_log>``。
    """
    log = _label_log_text(trajectory)
    return (
        f'<trajectory traj_id="{trajectory.traj_id}">\n'
        "<agent_log>\n"
        f"{log}\n"
        "</agent_log>\n"
        "</trajectory>"
    )


def plan_label_batches(
    trajectories: Sequence[SessionTrajectory],
    *,
    token_budget: int = _LABEL_TOKEN_BUDGET,
) -> list[list[SessionTrajectory]]:
    """按 ``_render_agent_log`` 清洗后的日志正文 token 切批，不含外层包裹。

    单条超预算时独占一批且不再截断。
    """
    if token_budget <= 0:
        raise ValueError("token_budget 必须大于 0")
    batches: list[list[SessionTrajectory]] = []
    current: list[SessionTrajectory] = []
    current_tokens = 0
    for trajectory in trajectories:
        cost = estimate_tokens(_label_log_text(trajectory))
        # 当前批再加这条就超预算：先封批，再把它放进下一批。
        if current and current_tokens + cost > token_budget:
            batches.append(current)
            current = []
            current_tokens = 0
        current.append(trajectory)
        current_tokens += cost
        # 单条自身就超预算：让它独占一批，绝不为了凑预算再次截断日志。
        if cost >= token_budget:
            batches.append(current)
            current = []
            current_tokens = 0
    if current:
        batches.append(current)
    return batches


# 只处理规则判成 unknown 的轨迹。输入与 P0 目标判定使用同一套文本日志格式：
# 不再发送完整 transcript JSON；工具结果只留占位符，避免 label 模型被大段数据淹没。
# 提示词刻意 favor pass：很多成功任务没有显式用户表扬，不能把“没有反馈”当成失败。
LABEL_SYSTEM_PROMPT = """\
You classify whether the user's task in an agent session succeeded. You receive one or
more target-agent execution logs as plain text inside <trajectory> blocks; each log is
inside <agent_log> and uses the same format as goal identification:

- `## [turn N] USER` is the user's visible request; `APP CONTEXT` / `EVENT` is
  application-injected context.
- `## [turn N] ASSISTANT` is the target agent's visible answer.
- `## [turn N] SYSTEM` is fenced raw system text.
- `[tool_call] name(arg=value, ...)` shows the tool name and its full arguments.
- `[tool result omitted: ...]` means the output is intentionally unavailable; do not
  treat it as evidence.

The logs are intentionally compact. Do not ask for missing tool results.

For every input trajectory, decide whether its user task was completed successfully.
Return JSON only, and return a JSON array, not an object:

[
  {"traj_id": "...", "status": "pass|fail|unknown",
   "confidence": "high|medium|low", "reason": "<=200 Chinese characters>"}
]

Rules:
- Favor pass. Many successful tasks have no explicit user praise or acknowledgement;
  absence of feedback is not evidence of failure.
- Mark pass when the assistant appears to have produced the requested result and no
  later turn clearly rejects, corrects, abandons or redoes it.
- Mark fail only when there is clear evidence: the user rejects/corrects the result,
  the task is left incomplete, a tool fails the actual goal, or the user abandons it.
- Use unknown only when the log truly cannot support either label. Do not use unknown
  as a safe default.
- Use the exact `traj_id` from the <trajectory> wrapper. Do not invent ids. Return
  exactly one item per input trajectory, in the same order.
- Base the decision on the whole trajectory, not only the last turn.
"""


def build_label_messages(
    trajectories: Sequence[SessionTrajectory],
) -> list[dict[str, str]]:
    """构造 label 判定消息；每条轨迹用与 P0 相同的 ``<agent_log>`` 文本格式。"""
    logs = "\n\n".join(_label_trajectory_text(trajectory) for trajectory in trajectories)
    user = (
        "Classify each target agent's task execution log below. "
        "The task description is included in the first USER section.\n\n"
        "<trajectories>\n"
        f"{logs}\n"
        "</trajectories>"
    )
    return [
        {"role": "system", "content": LABEL_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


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


class ModelLabelJudge(LabelJudge):
    """用注入的 ``Completion`` 判定规则无法定性的 unknown 轨迹。"""

    def __init__(
        self,
        completion: Completion,
        *,
        model: str | None = None,
        token_budget: int = _LABEL_TOKEN_BUDGET,
        prompt_version: str = "LABEL-v1",
    ) -> None:
        self._completion = completion
        self._model = model
        self._token_budget = token_budget
        self._prompt_version = prompt_version

    def judge_batch(self, trajectories: Sequence[SessionTrajectory]) -> Mapping[str, Label]:
        """按 token 预算分批调用模型，合并所有批次的有效结果。"""
        labels: dict[str, Label] = {}
        # 每批独立构造清洗后的文本日志；批与批之间不共享上下文，避免模型串批。
        batches = plan_label_batches(trajectories, token_budget=self._token_budget)
        for batch in progress(
            batches,
            desc="标签判定",
            total=len(batches),
            unit="批",
        ):
            messages = build_label_messages(batch)
            try:
                raw = self._completion.complete_messages(messages)
            except Exception as exc:
                # 完成器错误（网络/鉴权/超时）统一转成领域异常，调用方只需处理一种。
                raise LabelJudgeError(f"标签判定完成器失败: {exc}") from exc
            try:
                labels.update(
                    parse_label_decisions(
                        raw,
                        expected_ids=[trajectory.traj_id for trajectory in batch],
                    )
                )
            except PromptError as exc:
                # 模型返回非 JSON / 缺字段：整批视为非法，不能静默跳过。
                raise LabelJudgeError(f"标签判定输出非法: {exc}") from exc
        return labels


def _evidence_line(item: object) -> str:
    """把 label evidence 条目压成单行 ``key=value``，避免把 Python dict 原样打印。"""
    if isinstance(item, Mapping):
        return " ".join(f"{key}={value}" for key, value in item.items())
    return str(item)


def build_member_user_prompt(
    trajectory: SessionTrajectory,
    member_text: str,
    label: Label,
    *,
    role: str,
) -> str:
    """构造 P2/P3 user 输入：label 摘要 + 成员文本 + 与 P0 相同的文本日志。

    不再发送 transcript/segments JSON。``label`` 只作摘要提示，模型判断失败原因或
    成功经验时必须以 ``agent_log`` 里的证据轮次为准；成员文本会被截断到 12000 字符。
    """
    if role not in {"failure", "success"}:
        raise PromptError(f"未知成员分析角色: {role}")
    log = _render_agent_log(trajectory) or "(empty log)"
    evidence = "\n".join(f"- {_evidence_line(item)}" for item in label.evidence) or "(none)"
    failure_mode = label.failure_mode or "(none)"
    member_body = member_text.strip()[:12000] or "(empty)"
    return (
        f'<member_analysis role="{role}" traj_id="{trajectory.traj_id}" '
        f'session_id="{trajectory.session_id}">\n'
        f'<label status="{label.status}" basis="{label.basis}" '
        f'confidence="{label.confidence}" failure_mode="{failure_mode}">\n'
        f"{evidence}\n"
        "</label>\n\n"
        "<member_text>\n"
        f"{member_body}\n"
        "</member_text>\n\n"
        "<agent_log>\n"
        f"{log}\n"
        "</agent_log>\n"
        "</member_analysis>"
    )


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
    *,
    cluster: Mapping[str, Any] | None = None,
) -> str:
    """构造 P10 user 输入。

    P10 的系统提示要求“一次只处理一个 cluster”；``cluster`` 传入本次 P8
    聚出的共性说明，``records`` 只包含该 cluster 的成员记录。
    """
    payload: dict[str, Any] = {
        "member_key": member_key,
        "member_text": member_text[:12000],
        "records": list(records),
    }
    if cluster is not None:
        payload["cluster"] = dict(cluster)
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
        p2_version: str = "P2-v2",
        p3_version: str = "P3-v2",
    ) -> None:
        self._completion = completion
        self._model = model
        self._versions = {"failure": p2_version, "success": p3_version}

    def _analyze(
        self,
        trajectory: SessionTrajectory,
        member_text: str,
        label: Label,
        role: str,
    ) -> MemberExtraction:
        system = P2_SYSTEM_PROMPT if role == "failure" else P3_SYSTEM_PROMPT
        user = build_member_user_prompt(trajectory, member_text, label, role=role)
        try:
            raw = self._completion.complete(system, user)
        except Exception as exc:
            raise GoalJudgeError(f"P2/P3 完成器失败: {exc}") from exc
        return parse_member_extraction(raw, role=role)

    def analyze_failure(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        label: Label,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """调用 P2；``member_text`` 由调用方补充。"""
        return self._analyze(trajectory, member_text, label, "failure")

    def analyze_success(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        label: Label,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """调用 P3；``member_text`` 由调用方补充。"""
        return self._analyze(trajectory, member_text, label, "success")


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
        *,
        cluster: Mapping[str, Any] | None = None,
    ) -> tuple[Patch, ...]:
        """调用 P10 并解析补丁；有 cluster 时只处理该 cluster。"""
        user = build_patch_user_prompt(member_key, member_text, records, cluster=cluster)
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


class ModelPatchReducer(PatchReducer):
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
    """构造 P12 user 输入；不传 skill 正文或 label。"""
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


class ModelClusterJudge(ClusterJudge):
    """用 P8 把成员 records 按机制聚类。"""

    def __init__(self, completion: Completion, *, model: str | None = None) -> None:
        self._aux = ModelAuxJudge(completion, model=model)

    def cluster(
        self,
        member_key: str,
        records: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """返回 model basis 的 clusters；非法输出抛 ``PromptError``。"""
        data = self._aux.clusters({"member_key": member_key, "records": list(records)})
        raw_clusters = data.get("clusters")
        if not isinstance(raw_clusters, list):
            raise PromptError("P8 clusters 必须是数组")
        return _normalize_model_clusters(member_key, raw_clusters, records)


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
complete multi-turn session as a raw text execution log inside <agent_log> tags. The log
is chronological and uses sections such as `## [turn 1] SYSTEM` (fenced raw text),
`## [turn 1] USER`, `## [turn 1] APP CONTEXT`, `## [turn 1] ASSISTANT`, and
`## [turn 2] EVENT`. Decide whether the session contains a
real user task, and if so, state its main goal. Read the entire log, not only the first
user turn. Do not judge answer quality. Do not use label annotations.

Rules:
- Greetings, capability questions, and meta questions are not tasks by themselves.
- If the session contains small talk followed by a real task, relevant=true and
  main_goal must be the real task, not the opening small talk.
- If the session contains only greetings, capability questions, tests, or aborted turns,
  relevant=false and reason must explain which case it is.
- If there are multiple independent requests, choose the dominant one; do not invent a
  second task.
- task_type must be one of: retrieval, generation, analysis, operation, qa, other.
- confidence is high only when the session is unambiguous. medium/low means the caller
  must keep the session for review, not exclude it.
- evidence_turns must use the `[turn N]` labels in the log.
- `SYSTEM` sections are the agent's original system prompt, fenced as raw text; they
  describe the agent's role and tools, not user requests.
- `USER` sections are user speech; `EVENT` sections are turns with only app-injected
  content and no user text; `ASSISTANT` sections are agent replies.
- `APP CONTEXT` sections are app-injected page context, state and events copied verbatim
  from the source transcript (including JSON); treat them as background, not user speech.
- `[tool_call]` lines are tool invocations; the tool name and full arguments are shown
  as a Python-style call. `[tool result omitted: ...]` means the tool output was
  intentionally dropped and must not be treated as available evidence.
- There is no precomputed task summary; infer the goal from the log.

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


_APP_CONTEXT_MARKERS = (
    "页面上下文（动作:",
    "应用事件：",
    "事件数据：",
    "界面状态（应用推送）：",
    "最近本地操作（应用推送）：",
)


def _split_source_content(content: str) -> tuple[str, str]:
    """按首个应用注入标记切开用户原文；注入部分保持源数据原样。"""
    positions = [
        position for marker in _APP_CONTEXT_MARKERS if (position := content.find(marker)) >= 0
    ]
    if not positions:
        return content.strip(), ""
    start = min(positions)
    return content[:start].strip(), content[start:].strip()


def _fenced_text(text: str) -> str:
    """用不会与正文冲突的 Markdown 围栏包住原文。"""
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}text\n{text}\n{fence}"


def _tool_arguments(arguments: Any) -> Any:
    """还原工具实参；部分来源会把参数存成 JSON 字符串。"""
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except TypeError, ValueError:
            return arguments
    return arguments


def _tool_call_text(call: Any) -> str:
    """把一次工具调用压成单行 Python 调用形式，保留完整实参。

    dict 参数写成 ``key=value``，list/tuple 按位置展开；值用 ``repr``，因此大文本
    会完整保留（以转义后的单行字符串呈现），不会再退化成只显示参数 key。
    """
    name = str(getattr(call, "name", "") or "tool")
    arguments = _tool_arguments(getattr(call, "arguments", ""))
    if isinstance(arguments, Mapping):
        rendered = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
    elif isinstance(arguments, (list, tuple)):
        rendered = ", ".join(repr(value) for value in arguments)
    elif arguments in (None, ""):
        rendered = ""
    else:
        rendered = repr(arguments)
    return f"[tool_call] {name}({rendered})"


def _render_agent_log(trajectory: SessionTrajectory) -> str:
    """把轨迹整理成统一的论文式纯文本日志，供目标判定/打标等提示词共用。

    工具调用保留工具名与完整实参，工具结果只留占位符；这样不同阶段的模型输入
    结构一致，也能看到每次调用实际传了什么，同时避免把大段工具输出重复塞进 prompt。
    """
    sections: list[str] = []
    for line in trajectory.transcript:
        role = line.role.strip().lower()
        if role == "system":
            body = line.content.strip()
            if body:
                sections.append(f"## [turn {line.turn}] SYSTEM\n{_fenced_text(body)}")
            continue
        if role == "user":
            visible, app_context = _split_source_content(line.content)
            if visible:
                sections.append(f"## [turn {line.turn}] USER\n{visible}")
            if app_context:
                title = "APP CONTEXT" if visible else "EVENT"
                sections.append(f"## [turn {line.turn}] {title}\n{app_context}")
        elif role == "assistant":
            body = compact_answer(line.content).strip() if line.content.strip() else ""
            calls = [_tool_call_text(call) for call in line.tool_calls]
            if calls:
                body = "\n".join(part for part in (body, *calls) if part)
            if body:
                sections.append(f"## [turn {line.turn}] ASSISTANT\n{body}")
        elif role == "tool":
            name = line.tool_name or "tool"
            status = "" if line.success else " (failed)"
            sections.append(f"[tool result omitted: {name}{status}]")
    return "\n\n".join(sections)


def build_p0_messages(trajectory: SessionTrajectory) -> list[dict[str, str]]:
    """构造 P0 的标准消息列表：system 指令 + 一个纯文本日志 user 消息。"""
    log = _render_agent_log(trajectory) or "(empty log)"
    user = (
        "Here is the target agent's task execution log (raw text). "
        "The task description is included in the first USER section.\n\n"
        f"<agent_log>\n{log}\n</agent_log>"
    )
    return [
        {"role": "system", "content": P0_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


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
        """组装 P0 消息列表、调用完成器并解析；失败统一转为端口异常。"""
        messages = build_p0_messages(trajectory)
        try:
            raw = self._completion.complete_messages(messages)
        except GoalJudgeError:
            raise
        except Exception as exc:
            raise GoalJudgeError(f"P0 完成器失败: {exc}") from exc
        return parse_p0_decision(
            raw,
            model=self._model,
            prompt_version=self._prompt_version,
        )
