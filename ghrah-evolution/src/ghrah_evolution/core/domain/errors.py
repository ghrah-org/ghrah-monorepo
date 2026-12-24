# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""能力自进化的核心异常。

这些异常只描述「输入源或轨迹产物」的问题，不绑定 CLI、HTTP 或数据库事务。
调用方应按异常类型决定跳过单条会话、终止任务或提示人工处理。
"""

from __future__ import annotations

__all__ = [
    "BranchNotFoundError",
    "EvolutionError",
    "GoalDecisionError",
    "GoalJudgeError",
    "LabelError",
    "LabelJudgeError",
    "LayoutError",
    "PackageWriteError",
    "PatchError",
    "PromptError",
    "SessionNotFoundError",
    "SourceError",
    "SourceSchemaError",
    "TaskNotFoundError",
    "TaskStateError",
    "TrajectoryError",
]


class EvolutionError(Exception):
    """能力自进化模块的基类异常。"""


class SourceError(EvolutionError):
    """会话库不可读、不可解析或缺少必要表。"""


class SourceSchemaError(SourceError):
    """会话库 schema 版本或关键列不符合约定。"""


class SessionNotFoundError(SourceError):
    """请求的会话不存在。"""


class BranchNotFoundError(SourceError):
    """请求的分支不存在，或会话没有任何可用分支。"""


class TrajectoryError(EvolutionError):
    """会话轨迹无法重建，例如节点链不完整或消息结构非法。"""


class PackageWriteError(EvolutionError):
    """轨迹包写出失败，例如目标目录已存在或内容不可序列化。"""


class GoalJudgeError(EvolutionError):
    """P0 端口调用失败；单条失败降级为 needs_review，不直接剔除。"""


class GoalDecisionError(EvolutionError):
    """P0 输出不符合契约；单条失败降级为 needs_review，不直接剔除。"""


class LabelJudgeError(EvolutionError):
    """未知 label 的模型判定端口调用失败。"""


class TaskNotFoundError(EvolutionError):
    """任务不存在。"""


class TaskStateError(EvolutionError):
    """任务或子任务的状态不允许当前操作。"""


class LabelError(EvolutionError):
    """标签事件非法或投影失败。"""


class LayoutError(EvolutionError):
    """任务目录布局不完整或路径越界。"""


class PatchError(EvolutionError):
    """补丁锚点不唯一、文件越界或目标文件非法。"""


class PromptError(EvolutionError):
    """P2/P3/P10 输出不符合契约。"""
