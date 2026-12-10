"""分支压缩与对话共用调度时使用的持久领取。"""

import sqlite3
from dataclasses import dataclass

from ghrah.agents.action_chain import ActionChains
from ghrah.agents.directory import AgentRun, AgentSession
from ghrah.agents.model_options import ModelOptions


@dataclass(frozen=True, slots=True)
class BranchCompactionLease:
    """当前实例占有的一个分支压缩槽。"""

    run: AgentRun
    request_id: str
    session_id: str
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
    session_id, branch_id = row["session_id"], row["branch_id"]
    configuration = chains.configuration(session_id, branch_id)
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
        session_id,
        branch_id,
        row["expected_head"],
        configuration.configuration.model_endpoint,
        compaction_scope(db, run.agent_id, session_id),
        configuration.configuration.model_options,
    )


def compaction_scope(
    db: sqlite3.Connection, agent_id: str, session_id: str
) -> tuple[str, str] | None:
    """从持久 Session 取得压缩所允许的对话范围。"""
    name = db.execute("SELECT name FROM sessions WHERE session_id = ?", (session_id,)).fetchone()[0]
    return AgentSession(agent_id, session_id, name).room_scope
