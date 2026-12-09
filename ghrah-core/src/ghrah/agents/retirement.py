"""Agent 退役屏障与历史身份保留。"""

import sqlite3

from ghrah.errors import CoreError
from ghrah.persistence.database import transaction

SCHEMA = """CREATE TABLE IF NOT EXISTS retired_agents (
    agent_id TEXT PRIMARY KEY REFERENCES agents(agent_id),
    finished INTEGER NOT NULL DEFAULT 0 CHECK (finished IN (0, 1))
)"""


def require_live_agent(db: sqlite3.Connection, agent_id: str) -> None:
    """拒绝向已开始退役的历史身份写入新的工作。"""
    if db.execute("SELECT 1 FROM retired_agents WHERE agent_id = ?", (agent_id,)).fetchone():
        raise CoreError("AGENT_RETIRED", "Agent 已进入删除流程")


def retire(db: sqlite3.Connection, project_id: str, agent_id: str, *, finish: bool) -> bool:
    """原子关闭全部分支的写入，确认离线后清理活跃配置。"""
    with transaction(db):
        if not db.execute(
            "SELECT 1 FROM project_agent_sources WHERE project_id = ? AND agent_id = ?",
            (project_id, agent_id),
        ).fetchone():
            raise CoreError("AGENT_NOT_FOUND", "该 Project 下没有此 Agent")
        state = db.execute(
            "SELECT finished FROM retired_agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if not finish:
            if state:
                return False
            if db.execute(
                """SELECT 1 FROM deliveries WHERE agent_id = ?
                     AND state IN ('pending', 'processing', 'paused', 'resume_queued')
                   UNION ALL SELECT 1 FROM branch_compaction_requests WHERE agent_id = ?
                     AND state IN ('queued', 'running')
                   UNION ALL SELECT 1 FROM context_requests WHERE agent_id = ?
                     AND state = 'running' LIMIT 1""",
                (agent_id, agent_id, agent_id),
            ).fetchone():
                raise CoreError("AGENT_BUSY", "Agent 仍有待处理轮次或压缩请求")
            db.execute("INSERT INTO retired_agents (agent_id) VALUES (?)", (agent_id,))
            return True
        if state is None:
            raise CoreError("AGENT_RETIREMENT_REQUIRED", "Agent 尚未进入删除流程")
        if state["finished"]:
            return False
        if db.execute(
            "SELECT 1 FROM agent_runs WHERE agent_id = ? AND active = 1", (agent_id,)
        ).fetchone():
            raise CoreError("AGENT_BUSY", "原 Agent 实例尚未退出")
        db.execute("DELETE FROM tool_bindings WHERE agent_id = ?", (agent_id,))
        db.execute("DELETE FROM ability_grants WHERE agent_id = ?", (agent_id,))
        db.execute("DELETE FROM agent_execution_policies WHERE agent_id = ?", (agent_id,))
        db.execute(
            "UPDATE agents SET model_endpoint = NULL, system_prompt = '' WHERE agent_id = ?",
            (agent_id,),
        )
        db.execute("UPDATE retired_agents SET finished = 1 WHERE agent_id = ?", (agent_id,))
        return True
