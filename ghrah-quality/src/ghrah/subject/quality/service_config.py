# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查的配置与 agentconf 端点发现。"""

from __future__ import annotations

from dataclasses import dataclass

from ghrah.subject.quality.errors import QualityUnavailableError

__all__ = [
    "QualityCheckSettings",
    "discover_tool_capable_endpoints",
]


def discover_tool_capable_endpoints(agentconf_db_path: str | None = None) -> list[str]:
    """列出 agentconf 里支持函数调用的 llm 端点（按名字升序）。

    质量检查是 agentic 的，必须能拿到工具调用；不支持 function calling 的端点
    不应该被自动选中（否则会跑出一个永远交不出结论的任务）。

    Args:
        agentconf_db_path: 受信配置库路径；``None`` 表示 agentconf 默认位置

    Returns:
        端点名列表；agentconf 不可用时抛 :class:`QualityUnavailableError`
    """

    try:
        from agentconf import AgentsConfig

        client = AgentsConfig(agentconf_db_path, read_only=True)
    except Exception as exc:  # noqa: BLE001 - agentconf 的异常类型不属于本模块
        raise QualityUnavailableError(f"agentconf 不可用: {exc}") from exc

    names: set[str] = set()
    try:
        with client:
            endpoints = client.list_model_endpoints(model_type="llm")
            for endpoint in endpoints:
                resolved = client.resolve_model_endpoint(endpoint.name)
                capabilities = getattr(resolved, "capabilities", None)
                if getattr(capabilities, "supports_function_calling", False):
                    names.add(endpoint.name)
    except Exception as exc:  # noqa: BLE001
        raise QualityUnavailableError(f"读取 agentconf 模型端点失败: {exc}") from exc
    return sorted(names)


@dataclass(frozen=True, slots=True)
class QualityCheckSettings:
    """模块级配置（由装配层显式注入，不读环境变量）。

    Attributes:
        default_model_endpoint: 默认模型端点名（agentconf 里的 ``endpoint_name``）；
            ``None`` 时尝试"引用原本配置"——agentconf 里唯一的函数调用端点，
            多候选则报错让调用方显式指定
        agentconf_db_path: 受信配置库路径；``None`` 表示用 agentconf 默认位置
        concurrency: 同时运行的任务数上限
        stale_after_s: 跨进程 ``running`` 的过期阈值（秒）
        max_turns: 单次检查的模型轮次上限
        max_tool_calls: 单次检查的工具调用上限
        timeout_s: 单次检查的整体超时（秒）
        body_limit: 首条消息里正文注入上限（字符）
        persist_trajectory: 是否落盘 agent 轨迹（用于解释判定）
        temperature: 采样温度；``None`` 表示用端点默认值
    """

    default_model_endpoint: str | None = None
    agentconf_db_path: str | None = None
    concurrency: int = 1
    stale_after_s: int = 1800
    max_turns: int = 12
    max_tool_calls: int = 40
    timeout_s: int = 300
    body_limit: int = 32_000
    persist_trajectory: bool = True
    temperature: float | None = 0.0
    max_attempts: int = 2
    """同一任务最多被恢复重跑几次（首次执行不算）：默认 2 表示最多共执行三次。"""
    heartbeat_interval_s: float | None = None
    """心跳间隔（秒）；``None`` 表示按 ``stale_after_s / 3`` 推导（上限 30 秒）。"""
