"""核对由 Init 接纳的精确 Agent 进程与当前项目归属。"""

from dataclasses import dataclass

from .agent_store import AgentStore
from .storage import SubjectError
from .validation import resource_id, text

SCHEME = "project-agent-access"
CONTRACT = "ghrah.project-agent-access/v1"
ACTION = "resolve"
IDENTITY_FIELDS = frozenset({"project_id", "agent_id", "instance_id"})


@dataclass(frozen=True, slots=True)
class ActiveAgent:
    """Init 接纳的一次 Project Agent 运行。"""

    project_id: str
    agent_id: str
    instance_id: str


def project_scope(path: str) -> str:
    """解析查询入口绑定的项目。"""
    if not path.startswith("/projects/"):
        raise SubjectError("NOT_FOUND", "项目归属查询资源不存在")
    return resource_id(path.removeprefix("/projects/"))


def _domain_id(value: object) -> str:
    if not isinstance(value, str) or text(value, 128) != value:
        raise SubjectError("INVALID_ARGUMENT", "进程域标识无效")
    return value


class ProjectAgentAccess:
    """按进程域记录活动实例，查询时复核持久归属。"""

    def __init__(self, agents: AgentStore) -> None:
        self._agents = agents
        self._active: dict[str, ActiveAgent] = {}

    def check_start(self, arguments: dict) -> dict[str, bool | str]:
        """按当前 Project 与 Agent 记录判断是否允许开机恢复。"""
        if arguments.keys() != {"project_id", "agent_id"}:
            raise SubjectError("INVALID_ARGUMENT", "恢复检查须指定 Project 和 Agent")
        try:
            policy = self._agents.startup_policy(arguments["project_id"], arguments["agent_id"])
        except SubjectError as exc:
            if exc.code in {"NOT_FOUND", "PROJECT_ARCHIVED", "AGENT_ARCHIVED", "AGENT_RETIRED"}:
                return {"allowed": False}
            raise
        if policy == "resume":
            return {"allowed": True}
        return {"allowed": False, "recovery": policy}

    @staticmethod
    def _identity(arguments: dict) -> tuple[str, ActiveAgent] | None:
        if not isinstance(arguments, dict):
            raise SubjectError("INVALID_ARGUMENT", "生命周期请求无效")
        project_service = str(arguments.get("service", "")).startswith("project-agent:")
        if not project_service and IDENTITY_FIELDS.isdisjoint(arguments):
            return None
        if not IDENTITY_FIELDS <= arguments.keys():
            raise SubjectError("INVALID_ARGUMENT", "Project Agent 生命周期身份不完整")
        return _domain_id(arguments.get("domain_id")), ActiveAgent(
            resource_id(arguments["project_id"]),
            resource_id(arguments["agent_id"]),
            resource_id(arguments["instance_id"]),
        )

    def admit(self, arguments: dict) -> bool:
        """接纳 Init 核定的实例。普通依赖者沿用常规就绪流程。"""
        identity = self._identity(arguments)
        if identity is None:
            return False
        domain_id, agent = identity
        if arguments.get("service") != f"project-agent:{agent.agent_id}":
            raise SubjectError("INVALID_ARGUMENT", "Project Agent 服务与业务身份不一致")
        self._agents.writable(agent.project_id, agent.agent_id)
        if self._active.get(domain_id) == agent:
            return False
        if domain_id in self._active or any(
            item.agent_id == agent.agent_id for item in self._active.values()
        ):
            raise SubjectError("CONFLICT", "Project Agent 已有活动实例")
        self._active[domain_id] = agent
        return True

    def withdraw(self, arguments: dict) -> bool:
        """只撤回匹配的域与实例，重复通知无副作用。"""
        identity = self._identity(arguments)
        if identity is None:
            return False
        domain_id, agent = identity
        if self._active.get(domain_id) != agent:
            return False
        del self._active[domain_id]
        return True

    def require_instance(self, project: str, agent: str, instance: str) -> None:
        """核对受信宿主提交的精确已接纳实例。"""
        if ActiveAgent(project, agent, instance) not in self._active.values():
            raise SubjectError("ACCESS_DENIED", "发件实例尚未接纳或已撤回")

    def for_instance(self, agent_id: str, instance_id: str) -> ActiveAgent:
        """从 Init 的接纳记录取得当前实例的可写项目归属。"""
        for agent in self._active.values():
            if (agent.agent_id, agent.instance_id) == (agent_id, instance_id):
                self._agents.writable(agent.project_id, agent.agent_id)
                return agent
        raise SubjectError("ACCESS_DENIED", "工具请求的 Agent 实例尚未接纳或已撤回")

    def resolve(self, project_id: str, arguments: dict) -> dict[str, str]:
        """按原进程域核定当前活动归属。"""
        if not isinstance(arguments, dict) or arguments.keys() != {"caller_domain_id"}:
            raise SubjectError("INVALID_ARGUMENT", "归属查询只接受调用进程域")
        agent = self._active.get(_domain_id(arguments["caller_domain_id"]))
        if agent is None or agent.project_id != project_id:
            raise SubjectError("ACCESS_DENIED", "调用者无此项目的活动 Agent 归属")
        try:
            self._agents.writable(project_id, agent.agent_id)
        except SubjectError as exc:
            raise SubjectError("ACCESS_DENIED", "调用者无此项目的活动 Agent 归属") from exc
        return {
            "project_id": project_id,
            "agent_id": agent.agent_id,
            "instance_id": agent.instance_id,
        }
