"""在分支当时可见的父链上还原可继承状态。"""

from dataclasses import asdict

from ghrah.legacy.agents.service.agent_state import assemble_state
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from pydantic_core import to_jsonable_python

from .ports import StateReader
from .scope import BranchScope


def node_state(reader: StateReader, scope: BranchScope, node_id: str | None) -> dict:
    """复用执行链的配置与状态解码，附件保留为引用。"""
    agent_id = scope.agent_id
    head = scope.head_node_id
    if node_id is None:
        node_id = head
    identifier(node_id, "节点标识")
    if not reader.includes(agent_id, head, node_id):
        raise CoreError("NODE_NOT_FOUND", "节点不属于所选历史")
    node = reader.node(agent_id, node_id)
    if node is None:
        raise CoreError("NODE_NOT_FOUND", "Agent 的 ActionChain 节点不存在")
    snapshot = reader.configuration(scope.branch_id, agent_id, node_id)
    state = assemble_state(reader.context(agent_id, node_id), snapshot)
    return {
        **asdict(scope),
        "node": asdict(node),
        "configuration_node_id": snapshot.source_node_id,
        "state": to_jsonable_python(state),
        "attachments": "references_only",
    }
