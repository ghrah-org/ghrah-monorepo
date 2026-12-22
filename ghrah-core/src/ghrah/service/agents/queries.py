"""ActionChain 读取应用服务：校验查询范围并投影分支、历史、拓扑与轮次事实。"""

from typing import Any

from ghrah.entity.common import ActionOutcome
from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.legacy.chat.actor import MAX_REPLY_BYTES
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import encoded_size, identifier
from ghrah.ports.agents import AgentChainReadPort
from ghrah.service.agents.topology import ANCESTOR_LIMIT, MAX_BRANCHES, topology
from ghrah.service.agents.views import (
    PAGE_SIZE,
    branch_cursor,
    branch_data,
    history_before,
    history_items,
    init_data,
    message_room,
    node_data,
    turn_wire,
)


class AgentChainQueryService:
    """在一致的 ActionChain 快照内提供只读查询，不承担写入编配。"""

    def __init__(self, reader: AgentChainReadPort) -> None:
        """持有 Agent 链只读端口。"""
        self._reader = reader

    def branches(
        self,
        *,
        agent_id: str,
        cursor: str | None = None,
        order: str = "id",
    ) -> ActionOutcome:
        """按 Agent 分页列出分支、链头及派生时间。"""
        with self._reader.snapshot() as reader:
            rows = reader.directory(agent_id, after=cursor, limit=PAGE_SIZE + 1, order=order)
        items = [{**branch_data(branch), **activity} for branch, activity in rows[:PAGE_SIZE]]
        next_cursor = branch_cursor(order, items[-1]) if len(rows) > PAGE_SIZE else None
        return ActionOutcome({"items": items, "next_cursor": next_cursor})

    def history(
        self,
        *,
        agent_id: str,
        branch_id: str,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> ActionOutcome:
        """使用十进制游标倒序读取有界节点页和最新可见用量。"""
        with self._reader.snapshot() as reader:
            reader.read_branch(agent_id, branch_id)
            if type(limit) is not int or not 1 <= limit <= PAGE_SIZE:
                raise CoreError("INVALID_ARGUMENT", "ActionChain 分页条数无效")
            before_sequence = history_before(before)
            rows = reader.history(agent_id, branch_id, before=before_sequence, limit=limit + 1)
            usage = (
                reader.usage_visible(agent_id, rows[0].node_id if rows else None)
                if before is None
                else None
            )
            items, next_cursor = history_items(
                rows, limit=limit, before=before_sequence, agent_id=agent_id
            )
            for item, node in zip(items, rows[:limit]):
                item["settlement"] = reader.settlement(node, branch_id)
        return ActionOutcome({"items": items, "next_cursor": next_cursor, "usage": usage})

    def topology(self, *, agent_id: str, branches: list) -> ActionOutcome:
        """读取一至六条分支归属及每条分支的有界真实祖先路径。"""
        if not isinstance(branches, list) or not 1 <= len(branches) <= MAX_BRANCHES:
            raise CoreError("INVALID_ARGUMENT", "请选择一至六条分支")
        with self._reader.snapshot() as reader:
            selected = {}
            for address in branches:
                if not isinstance(address, dict) or set(address) != {"branch_id"}:
                    raise CoreError("INVALID_ARGUMENT", "分支轨迹地址无效")
                branch_id = address["branch_id"]
                branch = reader.read_branch(agent_id, branch_id)
                if branch_id in selected:
                    raise CoreError("INVALID_ARGUMENT", "分支轨迹地址重复")
                selected[branch_id] = branch
            paths = [
                reader.ancestors(agent_id, branch.head_node_id, ANCESTOR_LIMIT)
                for branch in selected.values()
            ]
        return ActionOutcome(topology(agent_id, list(selected.values()), paths))

    def turn(
        self,
        *,
        agent_id: str,
        branch_id: str,
        turn_id: str,
        project_id: str | None = None,
        room_id: str | None = None,
        before_step: str | None = None,
    ) -> ActionOutcome:
        """读取所选分支可见前缀上的轮次、工具进度与有界步骤。"""
        with self._reader.snapshot() as reader:
            reader.read_branch(agent_id, branch_id)
            identifier(turn_id, "轮次标识")
            if before_step is not None:
                identifier(before_step, "步骤游标")
            head = reader.read_branch(agent_id, branch_id).head_node_id
            if head is None:
                raise CoreError("TURN_NOT_FOUND", "分支尚无链头")
            room = message_room(project_id, room_id)
            turn, progress = reader.turn_inspection(
                agent_id, branch_id, head, turn_id, room, before_step
            )
            wire = turn_wire(turn)
            if progress["clipped"]:
                wire.update(
                    reply=None,
                    finished_at=None,
                    error=None,
                    instance_id=None,
                    delivery_id=None,
                    generation=0,
                    pause_mode=None,
                )
            value = {
                **wire,
                **progress,
                "branch_id": branch_id,
                "head_node_id": head,
                "sender_is_agent": turn.message.sender_is_agent,
                "sender_id": turn.message.sender_id,
                "usage": reader.usage_visible(agent_id, head, turn_id),
            }
        return ActionOutcome(value)

    def node(
        self,
        *,
        agent_id: str,
        node_id: str,
        branch_id: str,
        diagnostic_after: int = 0,
    ) -> ActionOutcome:
        """读取目标分支内节点的引用、错误回执、回复正文与轮次用量。"""
        with self._reader.snapshot() as reader:
            reader.read_branch(agent_id, branch_id)
            identifier(node_id, "节点标识")
            if node_id == init_id(agent_id):
                return ActionOutcome({**init_data(agent_id), "fork_reason": None})
            node = reader.node(agent_id, node_id)
            detail: dict[str, Any] = node_data(node, agent_id)
            if node.kind == "model_replied":
                text = reader.reply_text(node.node_id)
                if text is not None and encoded_size(text) > MAX_REPLY_BYTES:
                    text = text[:2_048] + "\n…（较长回复已截取）"
                detail["model_text"] = text
            head = reader.visible_head(agent_id, branch_id, node_id)
            detail["settlement"] = reader.settlement(node, branch_id)
            detail["failure_log"] = reader.failure(node, branch_id, diagnostic_after)
            reason = reader.fork_reason(node, branch_id)
            usage = reader.usage_visible(agent_id, head, node.turn_id) if node.turn_id else None
        return ActionOutcome({**detail, "fork_reason": reason, "turn_usage": usage})

    def default_branch(self, *, agent_id: str, branch_id: str | None = None) -> ActionOutcome:
        """读取默认分支或核对指定分支的归属、写入状态与 Head。"""
        with self._reader.snapshot() as reader:
            if branch_id is None:
                branch_id = reader.default_branch(agent_id).branch_id
            identifier(branch_id, "分支标识")
            branch = reader.require_writable(agent_id, branch_id)
            if branch.head_node_id is None:
                raise CoreError("BRANCH_NOT_FOUND", "Agent 分支尚无链头")
            return ActionOutcome({**branch_data(branch), "init_node_id": init_id(agent_id)})

    def configuration(self, *, agent_id: str, branch_id: str) -> ActionOutcome:
        """读取选定分支当前链头对应的配置快照。"""
        with self._reader.snapshot() as reader:
            reader.read_branch(agent_id, branch_id)
        return ActionOutcome(self._reader.configuration(agent_id, branch_id))
