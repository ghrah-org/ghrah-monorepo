"""ActionChain 读面端口：以一致的只读快照暴露链、拓扑与轮次查询。"""

from contextlib import AbstractContextManager
from typing import Any, Protocol


class AgentChainReader(Protocol):
    """在同一个只读快照内读取分支、节点、轮次及用量。"""

    def directory(
        self,
        agent_id: str,
        *,
        after: str | None,
        limit: int,
        order: str,
    ) -> list[tuple[Any, dict[str, Any]]]:
        """返回分支目录项及派生活动时间。"""
        ...

    def read_branch(self, agent_id: str, branch_id: str) -> Any:
        """读取指定 Agent 的分支，不存在时抛出 CoreError。"""
        ...

    def history(
        self,
        agent_id: str,
        branch_id: str,
        *,
        before: int | None,
        limit: int,
    ) -> tuple[Any, ...]:
        """倒序读取指定分支的有界节点页。"""
        ...

    def usage_visible(
        self,
        agent_id: str,
        node_id: str | None,
        turn_id: str | None = None,
    ) -> dict[str, Any] | None:
        """读取指定链头或轮次的可见用量。"""
        ...

    def ancestors(
        self,
        agent_id: str,
        head_node_id: str | None,
        limit: int,
    ) -> tuple[Any, ...]:
        """沿父链读取至多 limit 个真实祖先节点。"""
        ...

    def turn_inspection(
        self,
        agent_id: str,
        branch_id: str,
        head_node_id: str,
        turn_id: str,
        room: Any,
        before_step: str | None,
    ) -> tuple[Any, dict[str, Any]]:
        """核验轮次在所选分支可见前缀内并返回进度。"""
        ...

    def node(self, agent_id: str, node_id: str) -> Any:
        """读取指定 Agent 下的单个节点。"""
        ...

    def reply_text(self, node_id: str) -> str | None:
        """读取模型回复节点保存的正文。"""
        ...

    def visible_head(self, agent_id: str, branch_id: str, node_id: str) -> str:
        """核对节点属于所选分支父链并返回当前链头。"""
        ...

    def failure(self, node: Any, offset: int) -> dict[str, Any] | None:
        """按终态节点读取异常日志分片。"""
        ...

    def fork_reason(self, node: Any, branch_id: str) -> str | None:
        """返回从该节点派生分支的状态限制。"""
        ...

    def default_branch(self, agent_id: str) -> Any:
        """读取 Agent 创建时已建立的主分支。"""
        ...

    def require_writable(self, agent_id: str, branch_id: str) -> Any:
        """核对分支归属与写入状态后返回分支。"""
        ...

    def configuration(self, agent_id: str, branch_id: str) -> dict[str, Any]:
        """读取分支当前链头对应的配置快照。"""
        ...


class AgentChainReadPort(Protocol):
    """提供 ActionChain 只读快照的端口。"""

    def snapshot(self) -> AbstractContextManager[AgentChainReader]:
        """开启固定多个读取结果的一致性视图。"""
        ...
