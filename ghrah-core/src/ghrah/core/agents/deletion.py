# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""在线和离线 Agent 共用的 Core 硬删除顺序。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from ghrah.ability.access import AbilityAccessStore, AccessIdentity
from ghrah.core.agents.instance_store import AgentInstanceStore

if TYPE_CHECKING:
    from ghrah.communication.message_manager import MessageManager


async def delete_agent_data(
    agent_id: str,
    *,
    relations: AbilityAccessStore | None,
    instances: AgentInstanceStore | None,
    stop: Callable[[], Awaitable[bool]] | None = None,
    messages: MessageManager | None = None,
) -> tuple[bool, bool]:
    """保留删除标记，停机后清理关系和快照。任一步失败都可按原 ID 重试。"""
    operator = (
        AccessIdentity(relations.scope_id, "deployment", None, operator=True)
        if relations is not None
        else None
    )
    if relations is not None:
        if messages is None:
            await relations.retire_agent(operator, agent_id)
        else:
            await messages.retire_agent(
                agent_id, lambda: relations.retire_agent(operator, agent_id)
            )
    stopped = await stop() if stop is not None else False
    if relations is not None:
        await relations.purge_agent_relations(operator, agent_id)
    deleted = await instances.delete(agent_id) if instances is not None else False
    return stopped, deleted
