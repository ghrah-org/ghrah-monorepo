"""分支压缩与对话共用调度时使用的持久领取。"""

import sqlite3
from dataclasses import dataclass

from ghrah.agents.action_chain import ActionChains
from ghrah.agents.directory import AgentRun
from ghrah.agents.model_options import ModelOptions


@dataclass(frozen=True, slots=True)
class BranchCompactionLease:
    """当前实例占有的一个分支压缩槽。"""

    run: AgentRun
    request_id: str
    branch_id: str
    expected_head: str
    model_endpoint: str | None
    room_scope: tuple[str, str] | None
    model_options: ModelOptions = ModelOptions()


def recover_branch_compactions(db: sqlite3.Connection) -> None:
    """结算原实例已受理的模型工作，保留尚未领取的请求。"""
    db.execute("""UPDATE branch_compaction_requests SET state = 'failed',
                  error = 'CONTEXT_INTERRUPTED' WHERE state = 'running'""")


def claim_branch_compaction(
    db: sqlite3.Connection, chains: ActionChains, run: AgentRun, row: sqlite3.Row
) -> BranchCompactionLease | None:
    """在公共调度事务内固定当前头和模型引用，失效请求直接结算。"""
    branch_id = row["branch_id"]
    configuration = chains.configuration(run.agent_id, branch_id)
    if configuration.head_node_id != row["expected_head"]:
        db.execute(
            """UPDATE branch_compaction_requests
               SET state = 'failed', error = 'BRANCH_HEAD_CONFLICT' WHERE sequence = ?""",
            (row["sequence"],),
        )
        return None
    db.execute(
        "UPDATE branch_compaction_requests SET state = 'running', instance_id = ? "
        "WHERE sequence = ?",
        (run.instance_id, row["sequence"]),
    )
    return BranchCompactionLease(
        run,
        row["request_id"],
        branch_id,
        row["expected_head"],
        configuration.configuration.model_endpoint,
        compaction_scope(db, run.agent_id, branch_id),
        configuration.configuration.model_options,
    )


def compaction_scope(
    db: sqlite3.Connection, agent_id: str, branch_id: str
) -> tuple[str, str] | None:
    """从创建分支的 Room 归属核定可见对话。"""
    row = db.execute(
        "SELECT project_id, room_id FROM action_chain_branches "
        "WHERE agent_id = ? AND branch_id = ?",
        (agent_id, branch_id),
    ).fetchone()
    return tuple(row) if row is not None and row["room_id"] is not None else None
