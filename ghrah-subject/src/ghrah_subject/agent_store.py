"""Project Agent 归属、模板快照和幂等创建进度。"""

import sqlite3

from .adapters.persistence.creation_store import RELATIONS, relation
from .projects import require_project
from .routing.template_models import encode
from .storage import SubjectError, Write, transaction
from .validation import PAGE_SIZE, page, page_args, resource_id, revision, text


def _view(row: sqlite3.Row) -> dict:
    return encode(relation(row))


class AgentStore:
    """只记录 Subject 持有的身份关系和展示信息。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        db.create_function("ghrah_casefold", 1, str.casefold, deterministic=True)

    def get(self, *, project_id: str, agent_id: str) -> dict:
        """校验项目归属，读取本地记录。"""
        row = self._db.execute(
            RELATIONS + " WHERE a.project_id=? AND a.agent_id=?",
            (resource_id(project_id), resource_id(agent_id)),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "该 Project 下没有此 Agent")
        return _view(row)

    def list(
        self,
        *,
        project_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
        include_archived: bool = False,
        archive_state: str | None = None,
        query: str = "",
    ) -> dict:
        """分页读取属于当前 Project 的 Agent。"""
        require_project(self._db, project_id)
        after, count = page_args(cursor, limit, include_archived)
        if archive_state not in (None, "active", "archived", "all"):
            raise SubjectError("INVALID_ARGUMENT", "归档筛选无效")
        archive = int(archive_state == "archived")
        all_states = archive_state == "all" or (archive_state is None and include_archived)
        needle = text(query, 320, empty=True).casefold()
        rows = self._db.execute(
            RELATIONS
            + """ WHERE a.project_id = :project AND a.agent_id > :after
            AND coalesce(d.finished,0)=0
            AND (:all_states OR archived = :archive)
            AND (:needle = '' OR instr(ghrah_casefold(name), :needle)
                 OR instr(ghrah_casefold(description), :needle) OR instr(a.agent_id, :needle))
            ORDER BY a.agent_id LIMIT :count""",
            {
                "project": project_id,
                "after": after,
                "all_states": all_states,
                "archive": archive,
                "needle": needle,
                "count": count,
            },
        )
        return page([_view(row) for row in rows], limit, "agent_id")

    def writable(self, project: str, agent: str) -> dict:
        """核对 Project 和 Agent 均处于可编辑状态。"""
        require_project(self._db, project, writable=True)
        row = self.get(project_id=project, agent_id=agent)
        if row.get("deletion_state"):
            raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")
        if row["archived"]:
            raise SubjectError("AGENT_ARCHIVED", "请先恢复 Agent")
        return row

    def require_not_retired(self, agent_id: str) -> None:
        """允许独立 Workspace 使用，拒绝为历史身份重新配置或启动。"""
        if self._db.execute(
            "SELECT 1 FROM agent_deletions WHERE agent_id = ?", (agent_id,)
        ).fetchone():
            raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")

    def startup_policy(self, project: str, agent: str) -> str:
        """读取当前 Agent 归属所允许的项目开机恢复策略。"""
        self.writable(project, agent)
        return require_project(self._db, project)["on_restart"]

    def update(
        self, *, project_id: str, agent_id: str, expected_revision: int, name: str, description: str
    ) -> Write:
        """条件写入 Project 展示字段。"""
        name, description = text(name, 160), text(description, 1600, empty=True)
        with transaction(self._db):
            old = self.writable(project_id, agent_id)
            revision(expected_revision, old["revision"])
            if (name, description) == (old["name"], old["description"]):
                return Write(old, False)
            self._db.execute(
                """UPDATE project_agents SET name = ?, description = ?, revision = revision + 1
                WHERE agent_id = ?""",
                (name, description, agent_id),
            )
            return Write(self.get(project_id=project_id, agent_id=agent_id), True)

    def archive(
        self, *, project_id: str, agent_id: str, expected_revision: int, archived: bool
    ) -> Write:
        """条件归档或恢复归属，保留身份和运行记录。"""
        if type(archived) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "归档状态无效")
        with transaction(self._db):
            require_project(self._db, project_id, writable=True)
            old = self.get(project_id=project_id, agent_id=agent_id)
            if old.get("deletion_state"):
                raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")
            revision(expected_revision, old["revision"])
            if old["archived"] == archived:
                return Write(old, False)
            self._db.execute(
                """UPDATE project_agents SET archived = ?, revision = revision + 1
                WHERE agent_id = ?""",
                (archived, agent_id),
            )
            return Write(self.get(project_id=project_id, agent_id=agent_id), True)
