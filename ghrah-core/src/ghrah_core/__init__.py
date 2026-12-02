"""既有 ghrah_core 调用方的兼容入口。"""

import sys
from importlib import import_module

from ghrah.core import Core, open_core

__all__ = ["Core", "open_core"]

_ALIASES = {
    "ability": "ghrah.ability",
    "ability.access": "ghrah.ability.access",
    "ability.builtin": "ghrah.ability.builtin",
    "ability.builtin.core_tools": "ghrah.ability.builtin.core_tools",
    "ability.builtin.fs_paths": "ghrah.ability.builtin.fs_paths",
    "ability.builtin.fs_tools": "ghrah.ability.builtin.fs_tools",
    "ability.catalog": "ghrah.ability.catalog",
    "ability.content": "ghrah.ability.content",
    "ability.package": "ghrah.ability.package",
    "ability.package.definition": "ghrah.ability.package.definition",
    "ability.package.digest": "ghrah.ability.package.digest",
    "ability.package.errors": "ghrah.ability.package.errors",
    "ability.package.groups": "ghrah.ability.package.groups",
    "ability.package.installed_runtime": "ghrah.ability.package.installed_runtime",
    "ability.package.installed_store": "ghrah.ability.package.installed_store",
    "ability.package.library": "ghrah.ability.package.library",
    "ability.package.lock": "ghrah.ability.package.lock",
    "ability.package.member": "ghrah.ability.package.member",
    "ability.package.member_tables": "ghrah.ability.package.member_tables",
    "ability.package.operation_schema": "ghrah.ability.package.operation_schema",
    "ability.package.paths": "ghrah.ability.package.paths",
    "ability.package.profile": "ghrah.ability.package.profile",
    "ability.package.schema_fields": "ghrah.ability.package.schema_fields",
    "ability.package.sources": "ghrah.ability.package.sources",
    "ability.package.yaml_input": "ghrah.ability.package.yaml_input",
    "ability.records": "ghrah.ability.records",
    "ability_access": "ghrah.ability.access",
    "ability_catalog": "ghrah.ability.catalog",
    "ability_records": "ghrah.ability.records",
    "actor": "ghrah.chat.actor",
    "agent_directory": "ghrah.agents.directory",
    "agents": "ghrah.agents",
    "agents.directory": "ghrah.agents.directory",
    "agents.termination": "ghrah.agents.termination",
    "agents.turn_executor": "ghrah.agents.turn_executor",
    "chat": "ghrah.chat",
    "chat.actor": "ghrah.chat.actor",
    "chat.runner": "ghrah.chat.runner",
    "chat.session": "ghrah.chat.session",
    "chat.store": "ghrah.chat.store",
    "communication": "ghrah.communication",
    "communication.queries": "ghrah.communication.queries",
    "communication.records": "ghrah.communication.records",
    "communication.service": "ghrah.communication.service",
    "communication.submission": "ghrah.communication.submission",
    "core": "ghrah.core",
    "core_schema": "ghrah.persistence.schema",
    "database": "ghrah.persistence.database",
    "errors": "ghrah.errors",
    "mcp": "ghrah.mcp",
    "mcp.result": "ghrah.mcp.result",
    "mcp.runtime": "ghrah.mcp.runtime",
    "message_queries": "ghrah.communication.queries",
    "message_records": "ghrah.communication.records",
    "message_service": "ghrah.communication.service",
    "messages": "ghrah.communication.submission",
    "persistence": "ghrah.persistence",
    "persistence.database": "ghrah.persistence.database",
    "persistence.schema": "ghrah.persistence.schema",
    "runner": "ghrah.chat.runner",
    "store": "ghrah.chat.store",
    "turn_executor": "ghrah.agents.turn_executor",
    "validation": "ghrah.validation",
}

for _alias, _canonical in _ALIASES.items():
    _module = import_module(_canonical)
    sys.modules[f"{__name__}.{_alias}"] = _module
    if "." not in _alias:
        globals()[_alias] = _module
