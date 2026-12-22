"""一次历史读取只依赖同一快照中的事实，接口不提供写入和事务控制。"""

from contextlib import AbstractContextManager
from typing import Protocol

from ghrah.legacy.agents.entity.branch_configuration import ConfigurationSnapshot
from ghrah.legacy.agents.service.agent_state import Context
from ghrah.legacy.agents.service.chain_records import ActionNode, AgentEvent
from ghrah.legacy.communication.records import TurnRecord

from .records import (
    Attempt,
    Consumption,
    InputWait,
    IterationIndex,
    IterationInput,
    Progress,
    ToolCallFact,
)


class EventReader(Protocol):
    """按 Agent 提交位置读取，不假定位置连续。"""

    def latest(self, agent_id: str) -> int:
        """返回最后一个位置，空历史返回零。"""
        ...

    def ends_batch(self, agent_id: str, position: int) -> bool:
        """确认位置属于指定 Agent 且为该 Agent 在批次中的末项。"""
        ...

    def events(self, agent_id: str, after: int, through: int, limit: int) -> tuple[AgentEvent, ...]:
        """返回左开右闭区间内按位置升序排列的有限事件。"""
        ...


class BranchReader(Protocol):
    """按稳定身份读取分支父链和轮次边界。"""

    def head(self, agent_id: str, branch_id: str, through: int) -> str | None:
        """定位历史分支头，包含派生时引用的来源节点。"""
        ...

    def prefix(self, agent_id: str, head: str, source: str) -> ActionNode | None:
        """取父链在来源分支上的最后一个节点。"""
        ...

    def fork_cutoff(self, branch_id: str, source: str) -> int:
        """沿派生路径找到来源分支的分叉上界。"""
        ...

    def position(self, event_id: str) -> int | None:
        """查节点所对应的事件位置。"""
        ...

    def turn(self, agent_id: str, turn_id: str) -> TurnRecord:
        """读取该 Agent 的触发投递和消息。"""
        ...

    def started(self, turn_id: str, through: int) -> bool:
        """检查截止前是否已开始轮次。"""
        ...

    def terminal(self, agent_id: str, turn_id: str, through: int) -> ActionNode | None:
        """返回截止前结算事件引用的节点。"""
        ...


class StateReader(Protocol):
    """只读取不可变的节点及其历史版本。"""

    def includes(self, agent_id: str, head: str, node_id: str) -> bool:
        """沿实际父边检查节点是否可达。"""
        ...

    def node(self, agent_id: str, node_id: str) -> ActionNode | None:
        """按 Agent 读取热表或归档中的节点。"""
        ...

    def configuration(self, branch_id: str, agent_id: str, node_id: str) -> ConfigurationSnapshot:
        """读取节点配置版本及来源。"""
        ...

    def context(self, agent_id: str, node_id: str) -> Context:
        """返回历史摘要和按采用顺序排列的内容。"""
        ...


class ToolReader(Protocol):
    """读取轮次或指定模型步骤的工具事实。"""

    def tools(self, turn_id: str, through: int, step: int | None) -> tuple[ToolCallFact, ...]:
        """只包含上界内已声明的调用，按声明顺序排列。"""
        ...


class TurnReader(ToolReader, Protocol):
    """读取轮次中截至指定位置的有序事实。"""

    def progress(self, turn_id: str, through: int) -> Progress | None:
        """读最后一个进度事件。"""
        ...

    def iterations(self, turn_id: str, through: int) -> tuple[IterationIndex, ...]:
        """按迭代号列出发起过尝试的请求。"""
        ...

    def consumptions(self, turn_id: str, through: int) -> tuple[Consumption, ...]:
        """按实际消费位置列出投递。"""
        ...

    def waits(self, turn_id: str, through: int) -> tuple[InputWait, ...]:
        """逐项读取最近的等待事件。"""
        ...


class IterationReader(ToolReader, Protocol):
    """从固定输入和物理尝试重建逻辑请求。"""

    def attempts(self, turn_id: str, iteration: int, through: int) -> tuple[Attempt, ...]:
        """按发起位置返回尝试，每个阶段限于上界以内。"""
        ...

    def inputs(self, turn_id: str, iteration: int) -> IterationInput | None:
        """读取已可见请求的固定输入，不访问当前策略。"""
        ...


class HistoryReader(EventReader, BranchReader, StateReader, TurnReader, IterationReader, Protocol):
    """所有读操作看到同一版本的历史。"""


class HistorySource(Protocol):
    """每次查询使用同一个只读快照。"""

    def snapshot(self) -> AbstractContextManager[HistoryReader]:
        """退出时释放自己的读取资源，保留调用方事务。"""
        ...


class PayloadReader(Protocol):
    """受管工具的分支正文能力，独立于历史查询。"""

    def saved_limit(self, turn_id: str, step: int) -> int | None:
        """读取原请求的正文预算。"""
        ...

    def page(
        self,
        agent_id: str,
        branch_id: str,
        file_ref: str,
        offset: int,
        limit: int,
        budget: int | None,
    ) -> dict:
        """只读取该分支范围内的文件。"""
        ...
