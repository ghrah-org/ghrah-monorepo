"""启动时选择目录源和读取端口。"""

from pathlib import Path

from ghrah_kernel.kernel_client import KernelClient

from ..adapters.agentconf import LocalEndpoints
from ..adapters.kernel.ability_catalog import KernelAbilities
from ..adapters.kernel.endpoint_catalog import RemoteEndpoints
from ..routing.dispatch import Dispatcher
from ..routing.facades.templates import TemplateFacade
from ..service.templates.catalog import TemplateCatalog
from ..service.templates.queries import TemplateQueries


def compose_queries(
    queries: TemplateQueries,
    caller: KernelClient,
    *,
    database: Path | None,
    agentconf: str | None,
    formats: list[str] | None,
    abilities: str | None,
) -> Dispatcher:
    """远程目录一经选定，运行时不切换至本地。"""
    allowed = tuple(formats or ())
    endpoints = (
        RemoteEndpoints(caller, agentconf, allowed)
        if agentconf
        else LocalEndpoints(database, allowed)
    )
    catalog = TemplateCatalog(endpoints, KernelAbilities(caller, abilities) if abilities else None)
    return Dispatcher(TemplateFacade(queries, catalog))
