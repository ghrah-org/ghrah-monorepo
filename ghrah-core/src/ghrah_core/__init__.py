"""既有 ghrah_core 调用方的兼容入口。"""

import sys
from importlib import import_module

from ghrah_core.legacy.core import Core, open_core

__all__ = ["Core", "open_core"]

_ALIASES = {
    "ability": "ghrah_core.legacy.ability",
    "ability.access": "ghrah_core.legacy.ability.access",
    "ability.builtin": "ghrah_core.legacy.ability.builtin",
    "ability.builtin.core_tools": "ghrah_core.legacy.ability.builtin.core_tools",
    "ability.catalog": "ghrah_core.legacy.ability.catalog",
    "ability.content": "ghrah_core.legacy.ability.content",
    "ability.package": "ghrah_core.legacy.ability.package",
    "ability.package.definition": "ghrah_core.legacy.ability.package.definition",
    "ability.package.digest": "ghrah_core.legacy.ability.package.digest",
    "ability.package.errors": "ghrah_core.legacy.ability.package.errors",
    "ability.package.groups": "ghrah_core.legacy.ability.package.groups",
    "ability.package.installed_runtime": "ghrah_core.legacy.ability.package.installed_runtime",
    "ability.package.installed_store": "ghrah_core.legacy.ability.package.installed_store",
    "ability.package.library": "ghrah_core.legacy.ability.package.library",
    "ability.package.lock": "ghrah_core.legacy.ability.package.lock",
    "ability.package.member": "ghrah_core.legacy.ability.package.member",
    "ability.package.member_tables": "ghrah_core.legacy.ability.package.member_tables",
    "ability.package.operation_schema": "ghrah_core.legacy.ability.package.operation_schema",
    "ability.package.paths": "ghrah_core.legacy.ability.package.paths",
    "ability.package.profile": "ghrah_core.legacy.ability.package.profile",
    "ability.package.schema_fields": "ghrah_core.legacy.ability.package.schema_fields",
    "ability.package.sources": "ghrah_core.legacy.ability.package.sources",
    "ability.package.yaml_input": "ghrah_core.legacy.ability.package.yaml_input",
    "ability.records": "ghrah_core.legacy.ability.records",
    "ability_access": "ghrah_core.legacy.ability.access",
    "ability_catalog": "ghrah_core.legacy.ability.catalog",
    "ability_records": "ghrah_core.legacy.ability.records",
    "actor": "ghrah_core.legacy.chat.actor",
    "agent_directory": "ghrah_core.legacy.agents.service.directory",
    "agents": "ghrah_core.legacy.agents",
    "chat": "ghrah_core.legacy.chat",
    "chat.actor": "ghrah_core.legacy.chat.actor",
    "chat.runner": "ghrah_core.legacy.chat.runner",
    "chat.session": "ghrah_core.legacy.chat.session",
    "chat.store": "ghrah_core.legacy.chat.store",
    "communication": "ghrah_core.legacy.communication",
    "communication.queries": "ghrah_core.legacy.communication.queries",
    "communication.records": "ghrah_core.legacy.communication.records",
    "communication.service": "ghrah_core.legacy.communication.service",
    "communication.submission": "ghrah_core.legacy.communication.submission",
    "core": "ghrah_core.legacy.core",
    "core_schema": "ghrah_core.legacy.persistence.schema",
    "database": "ghrah_core.legacy.persistence.database",
    "errors": "ghrah_core.legacy.errors",
    "mcp": "ghrah_core.legacy.mcp",
    "mcp.result": "ghrah_core.legacy.mcp.result",
    "mcp.runtime": "ghrah_core.legacy.mcp.runtime",
    "message_queries": "ghrah_core.legacy.communication.queries",
    "message_records": "ghrah_core.legacy.communication.records",
    "message_service": "ghrah_core.legacy.communication.service",
    "messages": "ghrah_core.legacy.communication.submission",
    "persistence": "ghrah_core.legacy.persistence",
    "persistence.database": "ghrah_core.legacy.persistence.database",
    "persistence.schema": "ghrah_core.legacy.persistence.schema",
    "runner": "ghrah_core.legacy.chat.runner",
    "store": "ghrah_core.legacy.chat.store",
    "turn_executor": "ghrah_core.legacy.agents.service.turn_service",
    "validation": "ghrah_core.legacy.validation",
}

for _alias, _canonical in _ALIASES.items():
    _module = import_module(_canonical)
    sys.modules[f"{__name__}.{_alias}"] = _module
    if "." not in _alias:
        globals()[_alias] = _module
