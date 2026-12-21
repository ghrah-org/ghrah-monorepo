"""分支压缩与对话共用调度时使用的持久领取。"""

import sqlite3

from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.service.action_chain import ActionChains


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
        configuration.configuration.model_options,
        configuration.configuration.communication_timeout,
    )
