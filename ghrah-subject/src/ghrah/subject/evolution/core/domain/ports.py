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
from collections.abc import Callable, Mapping
from pathlib import Path

from ghrah.subject.evolution.core.domain.errors import GoalJudgeError
from ghrah.subject.evolution.core.domain.models import (
    GoalDecision,
    MemberExtraction,
    Outcome,
    Patch,
    SessionTrajectory,
)

__all__ = [
    "CallableCompletion",
    "CallableGoalJudge",
    "Completion",
    "GoalJudge",
    "MemberJudge",
    "PatchJudge",
    "ReplayJudge",
    "StaticMemberJudge",
    "StaticPatchJudge",
    "StaticGoalJudge",
]


class Completion(ABC):
    """同步文本完成端点；真实实现可在内部封装异步 SDK。"""

    @abstractmethod
    def complete(self, system: str, user: str) -> str:
        """返回模型原始文本；失败时抛 ``GoalJudgeError``。"""


class CallableCompletion(Completion):
    """把普通函数包成 ``Completion``，用于测试或轻量适配。"""

    def __init__(self, function: Callable[[str, str], str]) -> None:
        self._function = function

    def complete(self, system: str, user: str) -> str:
        """调用注入函数。"""
        return self._function(system, user)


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


class MemberJudge(ABC):
    """成员级 P2/P3 端口；失败与成功分别调用。"""

    @abstractmethod
    def analyze_failure(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        outcome: Outcome,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回失败提取；无模型时返回空提取。"""

    @abstractmethod
    def analyze_success(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        outcome: Outcome,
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
        outcome: Outcome,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回空失败提取。"""
        return MemberExtraction(role="failure")

    def analyze_success(
        self,
        trajectory: SessionTrajectory,
        member_key: str,
        outcome: Outcome,
        *,
        member_text: str = "",
    ) -> MemberExtraction:
        """返回空成功提取。"""
        return MemberExtraction(role="success")


class PatchJudge(ABC):
    """P10/P11 补丁提案端口；只提案，不落盘。"""

    @abstractmethod
    def propose(
        self,
        member_key: str,
        member_text: str,
        records: tuple[dict[str, object], ...] | list[dict[str, object]],
    ) -> tuple[Patch, ...]:
        """返回补丁列表；无可用锚点时返回空。"""


class StaticPatchJudge(PatchJudge):
    """确定性空补丁器；无模型时明确返回 no_patch。"""

    def propose(
        self,
        member_key: str,
        member_text: str,
        records: tuple[dict[str, object], ...] | list[dict[str, object]],
    ) -> tuple[Patch, ...]:
        """返回空补丁集合。"""
        return ()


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
