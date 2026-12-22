"""为每次历史查询固定一个读取快照。"""

from dataclasses import asdict

from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.errors import CoreError

from .events import event_page
from .iteration import iteration_at
from .payload import read_payload
from .ports import HistorySource, PayloadReader
from .scope import branch_scope, history_position, turn_scope
from .state import node_state
from .turn import turn_at


class HistoryQueries:
    """读取原始事实，不调用模型、工具、宿主或实时配置解析器。"""

    def __init__(self, source: HistorySource, *, payloads: PayloadReader | None = None) -> None:
        self._source = source
        self._payloads = payloads

    def payload_page(
        self, address: ManagedCallAddress, *, file_ref: str, offset: int = 0, limit: int = 2048
    ) -> dict:
        """只使用已核定的调用身份解析当前分支文件。"""
        if self._payloads is None:
            raise CoreError("PAYLOAD_UNAVAILABLE", "未装配分支正文读取")
        return read_payload(self._payloads, address, file_ref, offset, limit)

    def events(
        self, *, agent_id: str, through: int | None = None, after: int = 0, limit: int = 50
    ) -> dict:
        """按提交位置分页，续页沿用首次返回的 through。分页游标不代表提交边界。"""
        with self._source.snapshot() as reader:
            end = history_position(reader, agent_id, through)
            return event_page(reader, agent_id, end, after, limit)

    def state(
        self,
        *,
        agent_id: str,
        branch_id: str,
        node_id: str | None = None,
        through: int | None = None,
    ) -> dict:
        """还原节点的四项状态和配置来源。附件只保留历史引用。"""
        with self._source.snapshot() as reader:
            scope = branch_scope(reader, agent_id, branch_id, through)
            return node_state(reader, scope, node_id)

    def iteration(
        self,
        *,
        agent_id: str,
        branch_id: str,
        turn_id: str,
        iteration: int,
        through: int | None = None,
    ) -> dict:
        """固定可见前缀，只返回原请求实际采用的输入和当时的执行进度。"""
        with self._source.snapshot() as reader:
            scope = turn_scope(reader, agent_id, branch_id, turn_id, through)
            return {
                **asdict(scope),
                **iteration_at(reader, turn_id, iteration, scope.visible_through, scope.clipped),
            }

    def turn(
        self, *, agent_id: str, branch_id: str, turn_id: str, through: int | None = None
    ) -> dict:
        """按实际消费而非队列相邻关系汇总投递、逻辑请求、等待与结算。"""
        with self._source.snapshot() as reader:
            scope = turn_scope(reader, agent_id, branch_id, turn_id, through)
            return turn_at(reader, scope)
