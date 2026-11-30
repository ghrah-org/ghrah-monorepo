# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""ActorAgent 默认构造器 — AgentBuilder。

将 ActorAgent 的依赖构造逻辑从 __init__ 中分离，
提供零配置的便捷创建路径（AgentBuilder.from_config），
同时支持依赖注入的纯构造路径（ActorAgent 直接调用）。

参照 Linux task_struct 模式：内核用指针引用 mm/fs/files/signal，
而非内联逻辑。AgentBuilder 扮演内核的初始化辅助，
将子系统的构造与组合从核心结构中分离。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from ghrah.ability.execution.executor import AbilityExecutor, LocalAbilityExecutor
from ghrah.agents.base import ActorAgent
from ghrah.context.manager import ContextManager
from ghrah.context.persistence import create_persistence
from ghrah.context.token_estimator import TokenEstimator
from ghrah.context.window import WindowManager
from ghrah.core.ability_protocol import AbilityProtocol
from ghrah.core.event_publisher import EventPublisher, NullEventPublisher
from ghrah.core.llm_protocol import LLMProtocol
from ghrah.llm.factory import LLMFactory
from ghrah.types.config_types import AgentConfig, WindowConfig

logger = logging.getLogger(__name__)


def _build_window_manager(
    config: WindowConfig,
    summary_llm_factory: Callable[[], LLMProtocol] | None = None,
    estimator: TokenEstimator | None = None,
) -> WindowManager:
    """从 WindowConfig 构建 WindowManager 实例。

    根据配置中的策略名称列表，创建对应的策略实例并组合到 WindowManager 中。
    ``summary_llm_factory`` 传入时，llm_summary 策略以惰性工厂回调持有 LLM 创建入口
    （首次 apply 时解析，memoize 成功结果），解除策略装配先于 LLM 创建的时序耦合。
    ``estimator`` 传入时作为 WindowManager 与各策略的统一估算口径（None 用
    模块级默认实例）。

    Args:
        config: 窗口管理配置
        summary_llm_factory: 可选的零参 LLM 工厂回调（闭包在
            ``_build_context_manager`` 处捕获 AgentConfig）
        estimator: 可选的 token 估算器实例

    Returns:
        配置好的 WindowManager 实例
    """
    from ghrah.chat.factory import ChatMessageFactory
    from ghrah.context.strategies.llm_summary import LLMSummaryStrategy
    from ghrah.context.strategies.sliding_window import SlidingWindowStrategy
    from ghrah.context.strategies.tool_call_fold import ToolCallFoldStrategy
    from ghrah.context.strategies.truncation import TruncationStrategy

    msg_factory = ChatMessageFactory()

    strategy_map = {
        "truncation": lambda: TruncationStrategy(estimator=estimator),
        "sliding_window": lambda: SlidingWindowStrategy(window_size=config.sliding_window_size),
        "tool_call_fold": lambda: ToolCallFoldStrategy(
            max_content_length=config.tool_call_max_length,
            message_factory=msg_factory,
        ),
        "llm_summary": lambda: LLMSummaryStrategy(
            llm=None,
            llm_factory=summary_llm_factory,
            message_factory=msg_factory,
            estimator=estimator,
        ),
    }

    strategies = []
    for name in config.strategies:
        factory_fn = strategy_map.get(name)
        if factory_fn is not None:
            strategies.append(factory_fn())
        else:
            logger.warning("Unknown window strategy: %s, skipping", name)

    return WindowManager(
        strategies=strategies,
        max_tokens=config.max_tokens,
        message_factory=msg_factory,
        estimator=estimator,
    )


def _render_cluster_context_section(cluster_context: dict[str, Any]) -> str:
    """渲染 [Cluster Context] prompt 注入段。

    形状（截断上限已在 SupervisorActor.get_cluster_context 侧落实）：
        [Cluster Context]
        members:
        - name: <name> | description: <desc> | tags: [a, b]

    Args:
        cluster_context: ``supervisor.get_cluster_context()`` 的返回

    Returns:
        渲染后的 prompt 段（不含尾随空行，由拼接方决定间距）
    """
    members = cluster_context.get("members", [])
    lines = ["[Cluster Context]"]
    if members:
        lines.append("members:")
        for m in members:
            tags = ", ".join(m.get("tags", []))
            tag_part = f" | tags: [{tags}]" if tags else ""
            lines.append(
                f"- name: {m.get('name', '')} | description: {m.get('description', '')}{tag_part}"
            )
    else:
        lines.append("members: (empty)")
    return "\n".join(lines)


def _render_environment_section(environment_info: dict[str, Any]) -> str:
    """渲染 [Environment] prompt 注入段（授权边界可查询，008 T-2）。

    形状（由 CoreUnit spawn 流程组装快照）：
        [Environment]
        deployment: subject-mounted
        workspace_root: /path/to/ws
        allowed_roots:
        - /path/to/ws
        hitl_timeout: unlimited

    Args:
        environment_info: 环境快照 dict

    Returns:
        渲染后的 prompt 段（不含尾随空行，由拼接方决定间距）
    """
    lines = ["[Environment]"]
    deployment = environment_info.get("deployment", "")
    lines.append(f"deployment: {deployment or 'standalone'}")
    for key in ("workspace_root", "default_working_dir"):
        value = environment_info.get(key)
        if value:
            lines.append(f"{key}: {value}")
    roots = environment_info.get("allowed_roots") or []
    if roots:
        lines.append("allowed_roots:")
        lines.extend(f"- {root}" for root in roots)
    hitl_timeout = environment_info.get("hitl_timeout")
    if hitl_timeout is not None and hitl_timeout < 0:
        lines.append("hitl_timeout: unlimited")
    elif hitl_timeout is not None:
        lines.append(f"hitl_timeout: {hitl_timeout}s")
    limit = environment_info.get("hitl_consecutive_timeout_limit")
    if limit and (hitl_timeout is None or hitl_timeout >= 0):
        lines.append(f"hitl_consecutive_timeout_limit: {limit}")
        lines.append(f"hitl_degraded_timeout: {environment_info.get('hitl_degraded_timeout')}s")
    return "\n".join(lines)


def _build_context_manager(
    config: AgentConfig,
    persistence_factory: Callable[[AgentConfig], Any] | None = None,
    llm_factory: Callable[[AgentConfig], LLMProtocol] | None = None,
    supervisor: Any = None,
    estimator: TokenEstimator | None = None,
    ability_content: Any = None,
) -> ContextManager:
    """从 AgentConfig 构建 ContextManager（含 WindowManager + Persistence）。

    ``persistence_factory`` 为 per-agent 注入点：传入时以工厂构造持久化后端
    （替代默认 ``create_persistence``）；None 时维持默认行为。

    ``llm_factory`` 以零参闭包（捕获此处作用域的 AgentConfig）注入 WindowManager
    的 llm_summary 策略，供其惰性解析 LLM。

    ``estimator`` 为统一 token 估算口径的注入点：WindowManager、策略、
    compact 回合、recall 经 ContextManager.token_estimator 出口共用同一
    实例；None 时全线回落模块级默认实例。

    集群身份注入（``config.cluster_context_injection=True`` 且 supervisor
    提供 ``get_cluster_context``）时，[Cluster Context] 段前置拼接
    system_prompt 头部；supervisor 不可用或缺方法 → 跳过注入 + warning
    （不阻断——structural typing 的 Subject 侧实现可能未提供该方法）。

    auto_persist 默认值（per-agent 注入语义）：``persistence_factory`` 注入
    即表达持久化意图（Subject 生产路径），无 context_config 显式声明时
    默认开启；未注入且无 context_config 时维持 False（standalone 测试
    行为不变）。context_config 提供时以其 auto_persist 为准。
    """
    from ghrah.chat.factory import ChatMessageFactory

    system_prompt = config.system_prompt
    if config.cluster_context_injection:
        get_ctx = getattr(supervisor, "get_cluster_context", None)
        if callable(get_ctx):
            try:
                section = _render_cluster_context_section(get_ctx())
                system_prompt = f"{section}\n\n{system_prompt}" if system_prompt else section
            except Exception:
                logger.warning(
                    "Cluster context injection failed for agent '%s' — skipping",
                    config.name,
                    exc_info=True,
                )
        else:
            logger.warning(
                "cluster_context_injection=True but supervisor unavailable "
                "or lacks get_cluster_context — skipping injection for '%s'",
                config.name,
            )

    # 环境信息注入（[Environment] 段前置；零隐式——须显式开关 + 快照齐备）
    if config.environment_context_injection and config.environment_info:
        try:
            env_section = _render_environment_section(config.environment_info)
            system_prompt = f"{env_section}\n\n{system_prompt}" if system_prompt else env_section
        except Exception:
            logger.warning(
                "Environment injection failed for agent '%s' — skipping",
                config.name,
                exc_info=True,
            )
    elif config.environment_context_injection:
        logger.warning(
            "environment_context_injection=True but environment_info missing "
            "— skipping injection for '%s'",
            config.name,
        )

    # 窗口管理器恒建：预算落定/观测与消息压缩是两个独立职责。
    # WindowManager 是预算的唯一载体（resolve_budget_from_capabilities 挂在它身上），
    # 若仅在 config.window 非空时才建，则 agentconf 解析出的 max_context_length
    # 无处落定，budget_tokens 恒为 0、budget_source 恒为 None——配置链在源头断开。
    # 未声明 window 时给零策略管理器：只承载预算落定与观测，不改变消息管道
    # （WindowManager.apply 对空策略返回浅拷贝，逐条消息不被改写）。
    # 显式声明时行为与既往完全一致（含 strategies 与 compact 参数）。
    message_factory = ChatMessageFactory()
    compact_kwargs: dict[str, Any] = {}
    if config.window is not None:
        summary_llm_factory = (lambda: llm_factory(config)) if llm_factory is not None else None
        window_manager = _build_window_manager(config.window, summary_llm_factory, estimator)
        compact_kwargs = {
            "compact_threshold": config.window.compact_threshold,
            "compact_keep_recent": config.window.compact_keep_recent,
            "compact_method": config.window.compact_method,
        }
    else:
        window_manager = WindowManager(
            strategies=[],
            max_tokens=None,
            message_factory=message_factory,
            estimator=estimator,
        )

    context_config = config.context
    persistence = None
    if persistence_factory is not None:
        # per-agent 注入：工厂直接生效（替代 context 配置判定）
        persistence = persistence_factory(config)
    elif context_config is not None:
        persistence = create_persistence(
            context_config,
            agent_name=config.effective_agent_id,
        )

    return ContextManager(
        # name 是 cluster 内可读地址；action-chain 必须按稳定 UUID 分区，
        # 否则同一 Project 的不同 cluster 中同名 agent 会覆盖彼此快照。
        agent_name=config.effective_agent_id,
        initial_state={},
        system_prompt=system_prompt,
        window_manager=window_manager,
        persistence=persistence,
        auto_persist=(
            context_config.auto_persist
            if context_config is not None
            else persistence_factory is not None
        ),
        message_factory=message_factory,
        estimator=estimator,
        ability_content=ability_content,
        **compact_kwargs,
    )


def default_llm_factory(db_path: str | None = None) -> Callable[[AgentConfig], LLMProtocol]:
    """构造绑定 AgentConf 库路径的默认 LLM 工厂。

    部署方把 AgentConf 库放进自定义位置（如 GHRAH_HOME 数据卷）时，spawn 校验、
    LLM 创建与实体模型目录必须读同一份库；``_default_llm_factory`` 保持不绑定
    路径的旧行为，本函数提供显式绑定入口。

    Args:
        db_path: AgentConf sqlite 路径；None = ``AgentsConfig`` 缺省
            （``~/.agentconf/config.db``）。

    Returns:
        ``(AgentConfig) -> LLMProtocol`` 工厂。
    """

    def factory(config: AgentConfig) -> LLMProtocol:
        from agentconf import AgentsConfig

        if not config.endpoint_name or not config.endpoint_name.strip():
            raise ValueError("endpoint_name is required; migrate legacy Agent configuration first")
        with AgentsConfig(db_path) as config_client:
            resolved = config_client.resolve_model_endpoint(config.endpoint_name)
        return LLMFactory.create(resolved, config.model_overrides)

    return factory


def _default_llm_factory(config: AgentConfig) -> LLMProtocol:
    """默认 LLM 工厂 — 从 agentconf 创建 ChatFormat（未绑定库路径的兼容入口）。"""
    return default_llm_factory()(config)


class AgentBuilder:
    """ActorAgent 的默认构造器 — 零配置便捷创建路径。"""

    @staticmethod
    def from_config(
        config: AgentConfig,
        abilities: list[AbilityProtocol] | None = None,
        supervisor: Any = None,
        ability_executor: AbilityExecutor | None = None,
        event_publisher: EventPublisher | None = None,
        llm_factory: Callable[[AgentConfig], LLMProtocol] | None = None,
        persistence_factory: Callable[[AgentConfig], Any] | None = None,
        tool_table_projector: Callable[[], Any] | None = None,
    ) -> ActorAgent:
        """从 AgentConfig 构建 ActorAgent（默认注入策略）。

        Args:
            config: Agent 配置
            abilities: 可选的自定义 Ability 列表。None 表示不自动注册。
            supervisor: Supervisor 引用
            ability_executor: 可选的 AbilityExecutor，默认创建 LocalAbilityExecutor
            event_publisher: 可选的 EventPublisher，默认 NullEventPublisher
            llm_factory: 可选的 LLM 工厂回调，默认从 agentconf 创建
            persistence_factory: 可选的 per-agent 持久化后端工厂
                （``(AgentConfig) -> PersistenceBackend | None``；None 走默认
                ``create_persistence``）。新 spawn 生效，存量 agent 不受影响。
            tool_table_projector: 可选的工具表投影器（builtin 模式由启动装配
                边界提供）；None = 旧模式静态工具表。

        Returns:
            配置好的 ActorAgent 实例
        """
        resolved_llm_factory = llm_factory or _default_llm_factory
        ability_content = getattr(abilities, "ability_content", None)
        context_manager = _build_context_manager(
            config,
            persistence_factory,
            llm_factory=resolved_llm_factory,
            supervisor=supervisor,
            ability_content=ability_content,
        )

        def _cm_factory() -> ContextManager:
            return _build_context_manager(
                config,
                persistence_factory,
                llm_factory=resolved_llm_factory,
                supervisor=supervisor,
                ability_content=ability_content,
            )

        if ability_executor is None:
            ability_executor = LocalAbilityExecutor(
                agent_name=config.name,
                hooks=[],
                event_publisher=event_publisher or NullEventPublisher(),
                workspace_root=config.workspace_root,
                supervisor=supervisor,
            )

        agent = ActorAgent(
            config=config,
            context_manager=context_manager,
            ability_executor=ability_executor,
            context_manager_factory=_cm_factory,
            supervisor=supervisor,
            event_publisher=event_publisher,
            llm_factory=resolved_llm_factory,
            tool_table_projector=tool_table_projector,
            tool_surface=getattr(abilities, "tool_surface", None),
        )

        if abilities is not None:
            for ability in abilities:
                agent.register_ability(ability)
        if getattr(abilities, "tool_surface", None) is not None:
            # 首次生成前从当前授权和模型窗口装配，不把全量定义先配置给模型。
            agent._bound_tools = []

        return agent
