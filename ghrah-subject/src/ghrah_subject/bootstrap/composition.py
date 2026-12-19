"""启动时选择目录源和读取端口。"""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ghrah_kernel.kernel_client import KernelClient

from ..adapters.agentconf import LocalEndpoints
from ..adapters.kernel.ability_catalog import KernelAbilities
from ..adapters.kernel.core_agents import KernelCoreAgents
from ..adapters.kernel.endpoint_catalog import RemoteEndpoints
from ..adapters.persistence.creation_store import SQLiteCreationStore
from ..adapters.persistence.template_reader import SQLiteTemplateReader
from ..adapters.persistence.template_writer import SQLiteTemplateWriter
from ..routing.dispatch import Dispatcher
from ..routing.facades.project_agents import ProjectAgentFacade
from ..routing.facades.templates import TemplateFacade
from ..service.project_agents.creation import AgentCreation
from ..service.project_agents.recovery import CreationRecovery
from ..service.project_agents.registry import CreationRegistry
from ..service.templates.catalog import TemplateCatalog
from ..service.templates.commands import TemplateCommands
from ..service.templates.queries import TemplateQueries
from .room_queries import room_queries


def template_commands(
    db: sqlite3.Connection, check_write: Callable[[dict], None] | None = None
) -> TemplateCommands:
    """写端口与主库共享事务，编号、时间和结果预算在装配时注入。"""
    return TemplateCommands(
        SQLiteTemplateWriter(db, check_write),
        lambda: uuid4().hex,
        lambda: datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )


def creation_registry(db: sqlite3.Connection) -> CreationRegistry:
    """为受理和登记注入同一个本地持久化端口与编号源。"""
    return CreationRegistry(SQLiteCreationStore(db), lambda: uuid4().hex)


def project_agents(
    db: sqlite3.Connection, caller: KernelClient, target: str, config: dict
) -> tuple[ProjectAgentFacade, CreationRecovery | None]:
    """未声明开关的旧发行版只允许显式同号重试。已启用时拒绝降级探测。"""
    registry = creation_registry(db)
    core = KernelCoreAgents(caller, target)
    recovery = None
    if "agent_creation_recovery" in config:
        enabled = config["agent_creation_recovery"]
        if type(enabled) is not bool:
            raise ValueError("agent_creation_recovery 必须是布尔值")
        recovery = CreationRecovery(registry, core if enabled else None)
    paused = config.get("agent_creation_paused", False)
    if type(paused) is not bool:
        raise ValueError("agent_creation_paused 必须是布尔值")
    service = AgentCreation(registry, core, recovery, paused=paused)
    return ProjectAgentFacade(service), recovery if config.get("agent_creation_recovery") else None


def compose_templates(
    db: sqlite3.Connection,
    caller: KernelClient,
    *,
    database: Path | None,
    agentconf: str | None,
    formats: list[str] | None,
    abilities: str | None,
    agents: ProjectAgentFacade | None = None,
    domains: dict[type, object | None] | None = None,
    check_write: Callable[[dict], None] | None = None,
) -> Dispatcher:
    """装配共用分派器。额外业务域按门面类型注入，显式传入 None 表示停用。"""
    allowed = tuple(formats or ())
    endpoints = (
        RemoteEndpoints(caller, agentconf, allowed)
        if agentconf
        else LocalEndpoints(database, allowed)
    )
    catalog = TemplateCatalog(endpoints, KernelAbilities(caller, abilities) if abilities else None)
    templates = TemplateFacade(
        TemplateQueries(SQLiteTemplateReader(db)), catalog, template_commands(db, check_write)
    )
    bindings = {TemplateFacade: templates, ProjectAgentFacade: agents}
    if domains is None:
        domains = room_queries(db).bindings(agents is not None)
    for facade, instance in domains.items():
        if facade in bindings:
            raise ValueError(f"重复装配门面 {facade.__name__}")
        bindings[facade] = instance
    return Dispatcher(bindings)
