"""持久化协调 Core、Init 和 Subject 的 Agent 删除。"""

import logging
import sqlite3
from collections.abc import Awaitable, Callable

from ghrah_kernel.provider import ProviderFault, ProviderResult

from .adapters.persistence.member_writer import SQLiteMemberTransaction
from .agent_store import AgentStore
from .projects import require_project
from .results import StorageError, SubjectError
from .service.room_members.commands import retire_members
from .storage import transaction
from .validation import revision
from .workspaces import Workspaces

DELETE = "project_agent_delete"
_LOG = logging.getLogger(__name__)


class AgentDeletions:
    """通过重复原身份的幂等步骤恢复删除进度。"""

    def __init__(
        self,
        db: sqlite3.Connection,
        agents: AgentStore,
        workspaces: Workspaces,
        core: Callable[[str, dict], Awaitable[dict]],
        control: Callable[[str, str, str], Awaitable[dict]],
    ) -> None:
        self._db, self._agents, self._workspaces = db, agents, workspaces
        self._core, self._control = core, control
        self._after = ""

    async def delete(
        self, *, project_id: str, agent_id: str, expected_revision: int, confirm: bool
    ) -> ProviderResult:
        """明确确认后保存删除意图，重试沿用同一身份。"""
        if confirm is not True:
            raise SubjectError("INVALID_ARGUMENT", "请确认永久删除 Agent")
        with transaction(self._db):
            agent = self._agents.get(project_id=project_id, agent_id=agent_id)
            state = agent.get("deletion_state")
            if state == "deleted":
                return ProviderResult({"agent_id": agent_id, "deleted": True}, "NO_EFFECT")
            if state is None:
                require_project(self._db, project_id, writable=True)
                revision(expected_revision, agent["revision"])
                self._db.execute("INSERT INTO agent_deletions (agent_id) VALUES (?)", (agent_id,))
        try:
            await self._continue(project_id, agent_id)
        except SubjectError as exc:
            if exc.code == "AGENT_BUSY":
                raise
            raise ProviderFault(exc.code, str(exc)) from exc
        return ProviderResult({"agent_id": agent_id, "deleted": True}, "EFFECT_OCCURRED")

    async def _continue(self, project_id: str, agent_id: str) -> None:
        address = {"agent_id": agent_id}
        try:
            await self._core("agent_retire", {**address, "finish": False})
        except SubjectError as exc:
            if exc.code == "AGENT_BUSY":
                with transaction(self._db):
                    self._db.execute(
                        "DELETE FROM agent_deletions WHERE agent_id = ? AND finished=0", (agent_id,)
                    )
            raise
        stopped = await self._control("stop", project_id, agent_id)
        if stopped.get("desired_state") != "stopped" or stopped.get("instance_id") is not None:
            raise ProviderFault("AGENT_CONTROL_FAILED", "原 Agent 实例尚未确认退出")
        await self._core("agent_retire", {**address, "finish": True})
        self._workspaces.forget_agent(project_id, agent_id)
        with transaction(self._db):
            retire_members(SQLiteMemberTransaction(self._db), project_id, agent_id)
            tombstone = self._db.execute(
                """UPDATE project_agents SET archived=1, description='', revision=revision+1
                   WHERE project_id=? AND agent_id=?""",
                (project_id, agent_id),
            )
            finished = self._db.execute(
                "UPDATE agent_deletions SET finished=1 WHERE agent_id=? AND finished=0", (agent_id,)
            )
            if tombstone.rowcount != 1 or finished.rowcount != 1:
                raise StorageError("Agent 删除未完整提交")

    async def recover_next(self) -> None:
        """每次恢复一项持久删除，失败时保留进度。"""
        row = self._db.execute(
            """SELECT a.project_id, d.agent_id FROM agent_deletions d
               JOIN project_agents a USING (agent_id)
               WHERE d.finished = 0 AND d.agent_id > ? ORDER BY d.agent_id LIMIT 1""",
            (self._after,),
        ).fetchone()
        if row is None:
            self._after = ""
            return
        self._after = row["agent_id"]
        try:
            await self._continue(row["project_id"], row["agent_id"])
        except (ProviderFault, SubjectError, StorageError, sqlite3.Error) as exc:
            _LOG.debug("Agent 删除等待重试：%s", exc)
