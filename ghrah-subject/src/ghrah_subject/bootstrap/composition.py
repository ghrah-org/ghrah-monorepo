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
from ..service.templates.catalog import TemplateCatalog
from ..service.templates.commands import TemplateCommands
from ..service.templates.queries import TemplateQueries


def template_commands(
    db: sqlite3.Connection, check_write: Callable[[dict], None] | None = None
) -> TemplateCommands:
    """写端口与主库共享事务，编号、时间和结果预算在装配时注入。"""
    return TemplateCommands(
        SQLiteTemplateWriter(db, check_write),
        lambda: uuid4().hex,
        lambda: datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )


def project_agent_facade(
    db: sqlite3.Connection, caller: KernelClient, target: str
) -> ProjectAgentFacade:
    """创建受理、派发与登记共享一个进程内的在途请求表。"""
    return ProjectAgentFacade(
        AgentCreation(SQLiteCreationStore(db), KernelCoreAgents(caller, target))
    )


def compose_templates(
    db: sqlite3.Connection,
    caller: KernelClient,
    *,
    database: Path | None,
    agentconf: str | None,
    formats: list[str] | None,
    abilities: str | None,
    agent_target: str | None = None,
    check_write: Callable[[dict], None] | None = None,
) -> Dispatcher:
    """远程目录一经选定，运行时不切换至本地。"""
    allowed = tuple(formats or ())
    endpoints = (
        RemoteEndpoints(caller, agentconf, allowed)
        if agentconf
        else LocalEndpoints(database, allowed)
    )
    catalog = TemplateCatalog(endpoints, KernelAbilities(caller, abilities) if abilities else None)
    return Dispatcher(
        TemplateFacade(
            TemplateQueries(SQLiteTemplateReader(db)), catalog, template_commands(db, check_write)
        ),
        project_agents=project_agent_facade(db, caller, agent_target) if agent_target else None,
    )
