"""把既有 Core 的 ActionChain 读取原语适配为 Agent 读面端口。"""

from collections.abc import Iterator
from contextlib import contextmanager
from itertools import islice
from typing import Any

from ghrah.ports.agents import AgentChainReader


class _CoreAgentChainReader:
    """在已经开启的 Core 只读快照内读取链事实。"""

    def __init__(self, core: Any) -> None:
        self._core = core
        self._chains = core.action_chains

    def directory(
        self,
        agent_id: str,
        *,
        after: str | None,
        limit: int,
        order: str,
    ) -> list[tuple[Any, dict[str, Any]]]:
        return list(self._chains.directory(agent_id, after=after, limit=limit, order=order))

    def read_branch(self, agent_id: str, branch_id: str) -> Any:
        return self._chains.read_branch(agent_id, branch_id)

    def history(
        self,
        agent_id: str,
        branch_id: str,
        *,
        before: int | None,
        limit: int,
    ) -> tuple[Any, ...]:
        return tuple(self._chains.history(agent_id, branch_id, before=before, limit=limit))

    def usage_visible(
        self,
        agent_id: str,
        node_id: str | None,
        turn_id: str | None = None,
    ) -> dict[str, Any] | None:
        return self._core.usage.visible(agent_id, node_id, turn_id)

    def ancestors(
        self,
        agent_id: str,
        head_node_id: str | None,
        limit: int,
    ) -> tuple[Any, ...]:
        return tuple(islice(self._chains.nodes.ancestors(agent_id, head_node_id), limit))

    def turn_inspection(
        self,
        agent_id: str,
        branch_id: str,
        head_node_id: str,
        turn_id: str,
        room: Any,
        before_step: str | None,
    ) -> tuple[Any, dict[str, Any]]:
        return self._chains.inspection.turn(
            agent_id, branch_id, head_node_id, turn_id, room, before_step
        )

    def node(self, agent_id: str, node_id: str) -> Any:
        return self._chains.node(agent_id, node_id)

    def reply_text(self, node_id: str) -> str | None:
        return self._core.usage.reply_text(node_id)

    def visible_head(self, agent_id: str, branch_id: str, node_id: str) -> str:
        return self._chains.visible_head(agent_id, branch_id, node_id)

    def failure(self, node: Any, offset: int) -> dict[str, Any] | None:
        return self._chains.inspection.failure(node, offset)

    def fork_reason(self, node: Any, branch_id: str) -> str | None:
        return self._chains.fork_reason(node, branch_id)

    def default_branch(self, agent_id: str) -> Any:
        return self._chains.default_branch(agent_id)

    def require_writable(self, agent_id: str, branch_id: str) -> Any:
        return self._chains.require_writable(agent_id, branch_id)

    def configuration(self, agent_id: str, branch_id: str) -> dict[str, Any]:
        return self._chains.configuration(agent_id, branch_id)


class AgentChainQueryAdapter:
    """连接 Core 的链读取快照与用量、回复事实。"""

    def __init__(self, core: Any) -> None:
        """持有提供 ActionChain 与用量事实的 Core。"""
        self._core = core

    @contextmanager
    def snapshot(self) -> Iterator[AgentChainReader]:
        """开启固定链读取视图，并把同一视图交给读面端口。"""
        reader = _CoreAgentChainReader(self._core)
        with self._core.action_chains.snapshot():
            yield reader
