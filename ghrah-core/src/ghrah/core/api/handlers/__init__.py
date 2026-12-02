# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""能力处理器的汇总入口。

键必须与 :data:`ghrah.core.api.interfaces.CORE_INTERFACES` 完全一致，
否则 :class:`ghrah.core.api.runtime.CoreRuntime` 在构造时就会失败。
"""

from __future__ import annotations

from ghrah.protocol.interface import Handler

from ghrah.core.api.handlers.abilities import make_ability_handlers, make_catalog_handlers
from ghrah.core.api.handlers.agents import make_agent_config_handlers, make_agent_handlers
from ghrah.core.api.handlers.branches import make_branch_handlers
from ghrah.core.api.handlers.deliveries import make_delivery_handlers
from ghrah.core.api.handlers.mailbox import make_mailbox_handlers
from ghrah.core.api.handlers.manifests import make_manifest_handlers
from ghrah.core.api.handlers.messages import make_message_handlers
from ghrah.core.api.handlers.nodes import make_node_handlers
from ghrah.core.api.handlers.permissions import make_permission_handlers
from ghrah.core.api.handlers.session_write import make_session_write_handlers
from ghrah.core.api.handlers.sessions import make_session_handlers
from ghrah.core.api.handlers.shell import make_shell_handlers
from ghrah.core.api.handlers.turn import make_hitl_handlers, make_turn_handlers
from ghrah.core.read.ability import AbilityReadStore
from ghrah.core.read.agent_config import AgentConfigReadStore
from ghrah.core.read.queries import ChainQueries, MailboxQueries, TranscriptQueries, TurnQueries
from ghrah.core.units.registry import RuntimeRegistry

__all__ = ["build_catalog_handlers", "build_handlers"]


def build_handlers(
    store: ChainQueries,
    mailbox: MailboxQueries,
    abilities: AbilityReadStore,
    agents: RuntimeRegistry,
    turns: TurnQueries,
    transcript: TranscriptQueries,
    config: AgentConfigReadStore,
    *,
    writable: bool,
) -> dict[str, Handler]:
    """汇总全部能力处理器。

    Args:
        store: 链数据只读适配层
        mailbox: 消息表只读适配层
        abilities: 能力关系库只读适配层
        agents: 运行时注册表
        turns: 轮次和审批只读适配层
        transcript: Room 日志引用只读适配层
        config: Agent 配置聚合
        writable: 当前作用域是否可接受实例配置写入

    Returns:
        能力名到处理器的映射
    """
    return {
        **make_node_handlers(store),
        **make_turn_handlers(turns, agents),
        "transcript.facts": transcript.facts,
        **make_hitl_handlers(turns),
        **make_session_handlers(store),
        **make_branch_handlers(store),
        **make_mailbox_handlers(mailbox, agents),
        **make_delivery_handlers(mailbox, agents),
        **make_ability_handlers(abilities),
        **make_agent_handlers(agents, config, writable=writable),
        **make_agent_config_handlers(config, agents, writable=writable),
        **make_permission_handlers(abilities, config),
        **make_session_write_handlers(agents),
        **make_message_handlers(agents),
        **make_manifest_handlers(agents),
    }


def build_catalog_handlers(abilities: AbilityReadStore) -> dict[str, Handler]:
    """汇总全局目录端口的处理器（无作用域，不打开数据库）。

    Args:
        abilities: 能力关系库只读适配层（``scope_id=None``）

    Returns:
        能力名到处理器的映射
    """
    return {**make_catalog_handlers(abilities), **make_shell_handlers()}
