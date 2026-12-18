"""兼容重组前的能力包导入路径。"""

import sys
from importlib import import_module

_MODULES = (
    "definition",
    "digest",
    "errors",
    "groups",
    "installed_runtime",
    "installed_store",
    "library",
    "lock",
    "member",
    "member_tables",
    "operation_schema",
    "paths",
    "schema_fields",
    "sources",
    "yaml_input",
)

for _name in _MODULES:
    _module = import_module(f"ghrah_core.legacy.ability.package.{_name}")
    globals()[_name] = _module
    sys.modules[f"{__name__}.{_name}"] = _module

kernel_tools = import_module("ghrah_core.legacy.ability.builtin.core_tools")
sys.modules[f"{__name__}.kernel_tools"] = kernel_tools
