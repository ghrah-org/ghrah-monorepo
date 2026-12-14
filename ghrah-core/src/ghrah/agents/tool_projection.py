"""投影工具调用和结果，保留调用顺序、原身份和完整执行事实。"""

import sqlite3
from dataclasses import replace

from ghrah.ability.records import MAX_TOOL_BYTES, JsonValue
from ghrah.agents.ask import ASK
from ghrah.agents.turn_state import ToolCall, ToolResult
from ghrah.communication.records import DeliveryClaim
from ghrah.persistence.payload_files import PayloadFiles


def model_pair(
    db: sqlite3.Connection, claim: DeliveryClaim, call: ToolCall, value: JsonValue
) -> tuple[ToolCall, ToolResult]:
    """向下一步模型暴露有界预览。工具执行和恢复始终读取原始账本。"""
    limit = (claim.tool_policy.payload_fold_bytes if claim.tool_policy else None) or MAX_TOOL_BYTES
    files = PayloadFiles(db, claim.run.agent_id, claim.turn.delivery.branch_id)
    arguments = files.project(call.arguments, limit)
    # 人工答复已在提交时转为引用，避免把引用本身再次折叠。
    policy = claim.tool_policy
    if not (policy and any(tool.name == call.name and tool.ref == ASK for tool in policy.managed)):
        value = files.project(value, limit, result=True)
    return replace(call, arguments=arguments), ToolResult(call.call_id, value)
