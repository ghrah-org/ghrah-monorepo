"""约束 Core 新分层的依赖方向，防止适配器和路由重新渗入业务实现。"""

import ast
from collections.abc import Iterator
from importlib.util import find_spec
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src"
LAYERS = ("entity", "ports", "routing", "service", "adapters", "bootstrap")
LEGACY_LAYER = "legacy"
TOP_LEVEL_PACKAGES = frozenset(
    {
        *LAYERS,
        LEGACY_LAYER,
        "ability_management",
        "ability_packages",
        "builtin_abilities",
        "project_runtime",
    }
)
TOP_LEVEL_MODULES = frozenset(
    {
        "agent_management",
        "executor_registry",
        "message_management",
        "model",
        "runtime",
    }
)
INTERNAL_TOP_LEVEL = TOP_LEVEL_PACKAGES | TOP_LEVEL_MODULES
ALLOWED_INTERNAL_LAYERS = {
    "entity": frozenset({"entity"}),
    "ports": frozenset({"ports", "entity"}),
    "routing": frozenset({"routing", "entity"}),
    "service": frozenset({"service", "entity", "ports"}),
    "adapters": frozenset({"adapters", "entity", "ports"}),
}


def _module_name(path: Path) -> str:
    """把包内文件路径转换为点分模块名。"""
    parts = list(path.relative_to(PACKAGE).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _internal_imports(path: Path) -> Iterator[str]:
    """产出文件中指向 Core 内部模块的导入目标。"""
    module = _module_name(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package_parts = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in INTERNAL_TOP_LEVEL:
                    yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(package_parts) - (node.level - 1)
                base = package_parts[:keep]
                if node.module:
                    base.append(node.module)
                target = ".".join(base)
            else:
                target = node.module or ""
            if target.split(".")[0] in INTERNAL_TOP_LEVEL:
                yield target
                for alias in node.names:
                    if alias.name != "*":
                        yield f"{target}.{alias.name}"


def _is_module(target: str, module: str) -> bool:
    """判断导入目标是否指向指定模块或其子模块。"""
    return target == module or target.startswith(f"{module}.")


def test_new_layers_only_import_inward() -> None:
    violations: list[str] = []
    for layer in LAYERS:
        allowed = ALLOWED_INTERNAL_LAYERS.get(layer)
        if allowed is None:
            continue
        for path in sorted((PACKAGE / layer).rglob("*.py")):
            for target in _internal_imports(path):
                imported_layer = target.split(".")[0]
                if imported_layer == LEGACY_LAYER:
                    # 旧域尚未迁入分层；过渡期等价于原先 import ghrah.* 的外部依赖。
                    continue
                if imported_layer not in allowed:
                    relative = path.relative_to(PACKAGE)
                    violations.append(f"{relative} -> {target}")
    assert violations == []


def test_bootstrap_imports_are_explicitly_contained() -> None:
    """只有 bootstrap 可以同时接触外部 SDK、旧服务和路由装配。"""
    forbidden_modules = (
        "project_runtime.core_management",
        "runtime",
        "model",
        "project_runtime.model_inputs",
        "message_management",
    )
    for path in sorted((PACKAGE / "bootstrap").glob("*.py")):
        targets = set(_internal_imports(path))
        for module in forbidden_modules:
            assert not any(_is_module(target, module) for target in targets), (path, module)
    entry = PACKAGE / "project_runtime" / "core_management.py"
    assert entry.read_text(encoding="utf-8").count("\n") < 20
    assert "bootstrap.application" in entry.read_text(encoding="utf-8")


def test_old_dispatch_module_is_removed() -> None:
    assert find_spec("project_runtime.core_actions") is None
    assert not (PACKAGE / "project_runtime" / "core_actions.py").exists()


def test_legacy_model_paths_only_reexport_adapters() -> None:
    import model as legacy_model
    from adapters.kernel.model_inputs import ProjectModelInputs as NewInputs
    from adapters.model import ChatExecution as NewExecution
    from adapters.model import ChatModel as NewModel
    from project_runtime import model_inputs as legacy_inputs

    assert legacy_model.ChatModel is NewModel
    assert legacy_model.ChatExecution is NewExecution
    assert legacy_inputs.ProjectModelInputs is NewInputs


def test_legacy_message_provider_only_reexports_bootstrap_adapter() -> None:
    from bootstrap.message_provider import MessageProvider as NewProvider
    from message_management import MessageProvider as LegacyProvider

    assert LegacyProvider is NewProvider


def test_legacy_room_messages_only_reexports_bootstrap_adapter() -> None:
    from bootstrap.room_provider import RoomProvider as NewProvider
    from project_runtime.room_messages import RoomMessages as LegacyProvider

    assert issubclass(LegacyProvider, NewProvider)


def test_agent_manager_is_thin_provider_facade() -> None:
    """AgentManager 只保留适配装配与处理器登记，业务实现留在应用服务与端口适配器。"""
    path = PACKAGE / "project_runtime" / "agent_manager.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    manager = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "AgentManager"
    )
    methods = {node.name for node in manager.body if isinstance(node, ast.FunctionDef)}
    assert methods == {"__init__", "handlers"}
    targets = set(_internal_imports(path))
    for forbidden in (
        "legacy.errors",
        "legacy.validation",
        "legacy.communication.records",
        "ability_management.ability_management",
    ):
        assert not any(_is_module(target, forbidden) for target in targets), forbidden
    required = {
        "adapters.agents.AgentChainQueryAdapter",
        "adapters.agents.AgentCommandAdapter",
        "service.agents.AgentManagerService",
    }
    assert required <= targets
