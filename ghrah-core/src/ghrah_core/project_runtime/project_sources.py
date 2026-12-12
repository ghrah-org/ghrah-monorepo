"""旧项目入口在切换期保留的归属检查。"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from ghrah.agents.directory import AgentDirectory, AgentTemplate
from ghrah.errors import CoreError
from ghrah.validation import identifier


@dataclass(frozen=True, slots=True)
class ProjectAgentSource:
    """创建回执使用的稳定身份和不可变模板参数。"""

    project_id: str
    request_id: str
    fingerprint: str
    template_revision: int
    max_iterations: int
    communication_timeout: float


class ProjectSources:
    """把项目关系限制在旧适配层，与创建回执原子提交。"""

    def __init__(self, agents: AgentDirectory) -> None:
        self._agents = agents
        self._db = agents._db

    def create(
        self,
        source: ProjectAgentSource,
        template: AgentTemplate,
        members: Callable[[], Iterable[tuple[str, str, str]]],
        *,
        bind_defaults: Callable[[str], None] | None = None,
        legacy_fingerprint: str | None = None,
    ) -> tuple[str, bool]:
        """沿用旧请求摘要，避免已有项目在升级后重复创建。"""

        def register(agent_id: str) -> None:
            self._db.execute(
                "INSERT INTO project_agent_sources (agent_id, project_id, template_revision) "
                "VALUES (?, ?, ?)",
                (agent_id, source.project_id, source.template_revision),
            )
            if bind_defaults is not None:
                bind_defaults(agent_id)

        return self._agents.create_once(
            principal="",
            request_id=source.request_id,
            fingerprint=source.fingerprint,
            legacy_fingerprint=legacy_fingerprint,
            name=f"project-agent-{source.request_id}",
            template=replace(
                template,
                max_iterations=source.max_iterations,
                communication_timeout=source.communication_timeout,
            ),
            members=members,
            bind_defaults=register,
        )

    def check_target(self, arguments: dict) -> None:
        """旧分支请求可以只带 Agent ID，也必须核实其项目归属。"""
        if "agent_id" not in arguments:
            return
        agent = arguments["agent_id"]
        identifier(agent, "Agent 标识")
        project = arguments.get("project_id")
        if project is None:
            self.source_project(agent)
        else:
            identifier(project, "项目标识")
            self.require(project, agent)

    def require(self, project_id: str, agent_id: str) -> dict:
        """校验旧项目调用方提交的 Agent 归属。"""
        row = self._db.execute(
            "SELECT template_revision FROM project_agent_sources "
            "WHERE project_id = ? AND agent_id = ?",
            (project_id, agent_id),
        ).fetchone()
        if row is None:
            raise CoreError("AGENT_NOT_FOUND", "该 Project 下没有此 Agent")
        return dict(row)

    def source_project(self, agent_id: str) -> str:
        """为旧发信工具找回来源项目。"""
        row = self._db.execute(
            "SELECT project_id FROM project_agent_sources WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise CoreError("AGENT_NOT_FOUND", "该 Agent 不属于受管 Project")
        return row["project_id"]
