"""Agent 领域端口：ActionChain 只读快照、分支与轮次命令、实例能力成员。"""

from contextlib import AbstractContextManager
from typing import Any, Literal, Protocol

from ghrah.entity.common import ActionOutcome

type ControlOperation = Literal["soft", "hard", "resume", "abort"]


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

    def failure(self, node: Any, branch_id: str, offset: int) -> dict[str, Any] | None:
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

    def settlement(self, node: Any, branch_id: str) -> str | None:
        """读取此节点在指定分支的结算类型。"""
        ...


class AgentChainReadPort(Protocol):
    """提供 ActionChain 只读快照的端口。"""

    def configuration(self, agent_id: str, branch_id: str) -> dict[str, Any]:
        """读取分支配置及实际可用的工具选择。"""
        ...

    def snapshot(self) -> AbstractContextManager[AgentChainReader]:
        """开启固定多个读取结果的一致性视图。"""
        ...


class AgentCommandPort(Protocol):
    """承载分支命令、轮次控制与分支压缩的写入端口。"""

    def require_branch(self, agent_id: str, branch_id: str) -> None:
        """核对分支属于指定 Agent，不存在时抛出 CoreError。"""
        ...

    def active_control_turn(self, agent_id: str, branch_id: str) -> Any | None:
        """读取分支上正在等待控制响应的轮次。"""
        ...

    def turn(self, agent_id: str, turn_id: str) -> Any:
        """读取指定轮次，不存在时抛出 CoreError。"""
        ...

    def request_control(
        self,
        agent_id: str,
        *,
        branch_id: str,
        turn_id: str,
        delivery_id: str,
        generation: int,
        request_id: str,
        instance_id: str | None,
        operation: ControlOperation,
    ) -> tuple[Any, bool]:
        """提交精确轮次控制命令并返回更新后的轮次与变化标记。"""
        ...

    def create_branch(
        self,
        agent_id: str,
        *,
        name: str,
        request_id: str,
    ) -> tuple[dict[str, Any], bool]:
        """在 Agent 逻辑起点创建分支并返回原始分支值与变化标记。"""
        ...

    def fork(
        self,
        agent_id: str,
        *,
        branch_id: str,
        node_id: str,
        name: str,
        request_id: str,
        terminal_only: bool,
    ) -> tuple[Any, bool]:
        """从选定节点派生分支并返回原始值与变化标记。"""
        ...

    def update_branch(
        self,
        agent_id: str,
        *,
        branch_id: str,
        name: str | None,
        expected_name: str | None,
        archive: bool,
    ) -> tuple[Any, bool]:
        """重命名或归档分支并返回原始值与变化标记。"""
        ...

    def configure(
        self,
        agent_id: str,
        *,
        branch_id: str,
        expected_head: str,
        configuration: dict[str, Any],
        request_id: str,
        expected_revision: str | None = None,
        tool_selection: list[dict[str, Any]] | None,
        tool_policy_editable: bool,
    ) -> tuple[dict[str, Any], bool]:
        """在指定链头提交执行配置并返回原始结果与变化标记。"""
        ...

    def submit_compaction(
        self,
        agent_id: str,
        *,
        branch_id: str,
        expected_head: str,
        request_id: str,
    ) -> tuple[dict[str, Any], bool]:
        """受理指定链头的分支压缩并返回原始结果与变化标记。"""
        ...

    def compaction_status(
        self,
        agent_id: str,
        *,
        branch_id: str,
        request_id: str | None,
    ) -> dict[str, Any]:
        """读取压缩请求与当前分支可见摘要版本。"""
        ...

    def notify(self, agent_id: str) -> None:
        """在压缩请求异步生效时唤醒目标 Agent 的执行器。"""
        ...


class AgentAbilityPort(Protocol):
    """承载实例成员池读写并返回中性结果信封的端口。"""

    def list_members(self, agent_id: str) -> ActionOutcome:
        """列出实例成员池的版本、可见与绑定状态。"""
        ...

    def update_members(self, agent_id: str, members: list[Any]) -> ActionOutcome:
        """以完整成员列表保存实例版本与绑定状态。"""
        ...
