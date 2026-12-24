# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""P0/P1-P12 提示词契约、解析器与同步模型适配器。

保留原有对外名字，负责拼装 prompt、解析 JSON 并把结果转成领域对象；模板、解析器与
日志渲染拆在同包主题模块，真实模型调用仍由 ``Completion`` 注入。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from ghrah_evolution.core.domain.errors import GoalJudgeError, LabelJudgeError, PromptError
from ghrah_evolution.core.domain.models import (
    GoalDecision,
    Label,
    MemberExtraction,
    Patch,
    RubricVerdict,
    SessionTrajectory,
)
from ghrah_evolution.core.domain.ports import (
    ClusterJudge,
    Completion,
    GoalJudge,
    LabelJudge,
    MemberJudge,
    PatchJudge,
    PatchReducer,
)
from ghrah_evolution.core.progress import progress
from ghrah_evolution.core.prompts import contract_log as _contract_log
from ghrah_evolution.core.prompts import contract_parsing as _contract_parsing
from ghrah_evolution.core.prompts.contract_log import _render_agent_log
from ghrah_evolution.core.prompts.contract_parsing import (
    _json_object,
    _normalize_model_clusters,
    parse_label_decisions,
    parse_member_extraction,
    parse_p0_decision,
    parse_patch_proposals,
    parse_reduced_patches,
    parse_rubric_verdict,
)
from ghrah_evolution.core.prompts.contract_templates import (
    _AUX_KEYS,
    _AUX_SYSTEM,
    LABEL_SYSTEM_PROMPT,
    P0_SYSTEM_PROMPT,
    P1_SYSTEM_PROMPT,
    P2_SYSTEM_PROMPT,
    P3_SYSTEM_PROMPT,
    P4_SYSTEM_PROMPT,
    P5_SYSTEM_PROMPT,
    P6_SYSTEM_PROMPT,
    P7_SYSTEM_PROMPT,
    P8_SYSTEM_PROMPT,
    P10_SYSTEM_PROMPT,
    P11_SYSTEM_PROMPT,
    P12_SYSTEM_PROMPT,
)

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

# 兼容旧的模块级私有接缝：名字仍可从 ``contracts`` 直接取用或替换。
_APP_CONTEXT_MARKERS = _contract_log._APP_CONTEXT_MARKERS
_fenced_text = _contract_log._fenced_text
_split_source_content = _contract_log._split_source_content
_tool_arguments = _contract_log._tool_arguments
_tool_call_text = _contract_log._tool_call_text
_json_array = _contract_parsing._json_array
_items = _contract_parsing._items
_strip_fence = _contract_parsing._strip_fence
_validate_patch_file = _contract_parsing._validate_patch_file


# 单批 label 判定的 token 预算；默认参数在定义时绑定，保持原值。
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
