# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化流程的模型与重放接口。

``GoalJudge`` / ``MemberJudge`` / ``PatchJudge`` / ``ReplayJudge`` 是各阶段的
注入点；真实实现负责组装提示词、调用模型、解析 JSON，本包只定义抽象契约与
确定性替身。调用失败必须抛端口异常，输出不符合契约必须抛对应 ``*Error``；
目标识别会把单条失败降级为 ``needs_review``。

所有实现都显式继承对应抽象基类，便于阅读时直接看到类型关系。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ghrah.subject.evolution.core.domain.errors import GoalJudgeError
from ghrah.subject.evolution.core.domain.models import (
    GoalDecision,
    Label,
    MemberExtraction,
    Patch,
    SessionTrajectory,
)

__all__ = [
    "CallableCompletion",
    "CallableGoalJudge",
    "ClusterJudge",
    "Completion",
    "GoalJudge",
    "LabelJudge",
    "MemberJudge",
    "PatchJudge",
    "PatchReducer",
    "ReplayJudge",
    "StaticClusterJudge",
    "StaticGoalJudge",
    "StaticLabelJudge",
    "StaticMemberJudge",
    "StaticPatchJudge",
    "StaticPatchReducer",
]


def _messages_as_two_parts(messages: Sequence[Mapping[str, str]]) -> tuple[str, str]:
    """把标准消息列表压成两段式文本，供只支持 ``system/user`` 的完成器使用。"""
    system_parts: list[str] = []
    dialogue: list[str] = []
    for message in messages:
        role = str(message.get("role", "")).strip() or "user"
        content = str(message.get("content", ""))
        if role == "system":
            system_parts.append(content)
        else:
            dialogue.append(f"{role}: {content}")
    return "\n\n".join(system_parts), "\n\n".join(dialogue)


class Completion(ABC):
    """同步文本完成端点；真实实现可在内部封装异步 SDK。"""

    @abstractmethod
    def complete(self, system: str, user: str) -> str:
        """返回模型原始文本；失败时抛 ``GoalJudgeError``。"""

    @abstractmethod
    def complete_messages(self, messages: Sequence[Mapping[str, str]]) -> str:
        """按标准 ``role`` / ``content`` 消息列表调用模型。"""


class CallableCompletion(Completion):
    """把普通函数包成 ``Completion``，用于测试或轻量适配。"""

    def __init__(self, function: Callable[[str, str], str]) -> None:
        self._function = function

    def complete(self, system: str, user: str) -> str:
        """调用注入函数。"""
        return self._function(system, user)

    def complete_messages(self, messages: Sequence[Mapping[str, str]]) -> str:
        """把消息列表压成两段式后调用注入函数。"""
        system, dialogue = _messages_as_two_parts(messages)
        return self._function(system, dialogue)


class GoalJudge(ABC):
    """P0 端口：输入一条会话轨迹，输出目标与相关性判定。"""

    @abstractmethod
    def judge(self, trajectory: SessionTrajectory) -> GoalDecision:
        """返回 P0 决策；失败时抛 ``GoalJudgeError``。"""


class StaticGoalJudge(GoalJudge):
    """按 ``traj_id`` 返回预置决策的确定性替身，用于测试与本地回放。"""

    def __init__(self, decisions: Mapping[str, GoalDecision]) -> None:
        self._decisions = dict(decisions)

    def judge(self, trajectory: SessionTrajectory) -> GoalDecision:
        """取预置决策；缺失即抛 ``GoalJudgeError``。"""
        decision = self._decisions.get(trajectory.traj_id)
        if decision is None:
            raise GoalJudgeError(f"没有轨迹 {trajectory.traj_id} 的 P0 决策")
        return decision


class CallableGoalJudge(GoalJudge):
    """把普通函数包成 ``GoalJudge``，便于注入轻量实现。"""

    def __init__(self, function: Callable[[SessionTrajectory], GoalDecision]) -> None:
        self._function = function

    def judge(self, trajectory: SessionTrajectory) -> GoalDecision:
        """调用注入函数。"""
        return self._function(trajectory)


class LabelJudge(ABC):
    """规则无法判定的会话 label 的模型判定端口。"""

    @abstractmethod
    def judge_batch(self, trajectories: Sequence[SessionTrajectory]) -> Mapping[str, Label]:
        """对一批轨迹返回 ``traj_id -> Label``。

        返回里缺少某个 ``traj_id`` 表示模型仍无法判定；调用方会丢弃这条轨迹，
        而不是把它继续当成 unknown 传给下游。
        """


class StaticLabelJudge(LabelJudge):
    """按 ``traj_id`` 返回预置 label 的确定性替身。"""

    def __init__(self, labels: Mapping[str, Label]) -> None:
        self._labels = dict(labels)

    def judge_batch(self, trajectories: Sequence[SessionTrajectory]) -> Mapping[str, Label]:
        """只返回预置且请求过的 label。"""
        return {
            trajectory.traj_id: label
            for trajectory in trajectories
            if (label := self._labels.get(trajectory.traj_id)) is not None
        }


class ClusterJudge(ABC):
    """P8 端口：把成员级 records 按失败/成功机制聚成 cluster。"""

    @abstractmethod
    def cluster(
        self,
        member_key: str,
        records: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """返回 cluster 列表。

        每个 cluster 至少包含 ``record_ids``；``title``/``mechanism`` 用于说明
        共性。调用方会把未覆盖的 records 补进确定性 fallback cluster，避免 P10
        漏看记录。
        """


class StaticClusterJudge(ClusterJudge):
    """返回预置 cluster 的确定性替身，用于测试。"""

    def __init__(self, clusters: Sequence[Mapping[str, Any]]) -> None:
        self._clusters = [dict(cluster) for cluster in clusters]

    def cluster(
        self,
        member_key: str,
        records: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """忽略输入，返回预置 cluster。"""
        return [dict(cluster) for cluster in self._clusters]


class MemberJudge(ABC):
    """成员级 P2/P3 端口；失败与成功分别调用。"""

    @abstractmethod
    def analyze_failure(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        label: Label,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回失败提取；无模型时返回空提取。"""

    @abstractmethod
    def analyze_success(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        label: Label,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回成功提取；无模型时返回空提取。"""


class StaticMemberJudge(MemberJudge):
    """确定性空分析器；用于流水线打通与回放，不伪造教训。"""

    def analyze_failure(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        label: Label,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回空失败提取。"""
        return MemberExtraction(role="failure")

    def analyze_success(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        label: Label,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回空成功提取。"""
        return MemberExtraction(role="success")


class PatchJudge(ABC):
    """P10 补丁提案端口；只提案，不落盘。"""

    @abstractmethod
    def propose(
        self,
        member_key: str,
        member_text: str,
        records: tuple[dict[str, object], ...] | list[dict[str, object]],
        *,
        cluster: Mapping[str, Any] | None = None,
    ) -> tuple[Patch, ...]:
        """返回补丁列表；无可用锚点时返回空。

        ``cluster`` 是该次 P10 调用对应的 P8 cluster；不传时兼容旧的“整批
        records 直接提案”行为。
        """


class PatchReducer(ABC):
    """P11 端口：合并同一成员多个 cluster 的补丁提案。"""

    @abstractmethod
    def reduce(
        self,
        member_key: str,
        patches: tuple[Patch, ...] | list[Patch],
    ) -> tuple[Patch, ...]:
        """返回合并/裁剪后的补丁列表。"""


class StaticPatchJudge(PatchJudge):
    """确定性空补丁器；无模型时明确返回 no_patch。"""

    def propose(
        self,
        member_key: str,
        member_text: str,
        records: tuple[dict[str, object], ...] | list[dict[str, object]],
        *,
        cluster: Mapping[str, Any] | None = None,
    ) -> tuple[Patch, ...]:
        """返回空补丁集合。"""
        return ()


class StaticPatchReducer(PatchReducer):
    """不合并、原样返回的确定性替身。"""

    def reduce(
        self,
        member_key: str,
        patches: tuple[Patch, ...] | list[Patch],
    ) -> tuple[Patch, ...]:
        """原样返回补丁。"""
        return tuple(patches)


class ReplayJudge(ABC):
    """版本级重放端口；由执行器实现，演化模块只消费结果。"""

    @abstractmethod
    def replay(
        self,
        trajectory: SessionTrajectory,
        *,
        baseline_root: Path,
        candidate_root: Path,
    ) -> dict[str, object]:
        """返回 ``{baseline_ok, candidate_ok, steps, output}``。"""
