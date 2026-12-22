"""约束 Core 新分层的依赖方向，防止适配器和路由重新渗入业务实现。"""

import ast
from collections.abc import Iterator
from importlib.util import find_spec
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "ghrah"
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
TOP_LEVEL_MODULES = frozenset(path.stem for path in PACKAGE.glob("*.py") if path.stem != "__init__")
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


def _core_target(name: str) -> str | None:
    """把 ghrah 命名空间下的导入目标还原为 Core 内的分层路径。"""
    parts = name.split(".")
    if len(parts) > 1 and parts[0] == "ghrah" and parts[1] in INTERNAL_TOP_LEVEL:
        return ".".join(parts[1:])
    return None


def _internal_imports(path: Path) -> Iterator[str]:
    """产出文件中指向 Core 内部模块的导入目标。"""
    module = _module_name(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package_parts = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _core_target(alias.name)
                if target is not None:
                    yield target
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(package_parts) - (node.level - 1)
                base = package_parts[:keep]
                if node.module:
                    base.append(node.module)
                target = ".".join(base)
            elif node.module == "ghrah":
                for alias in node.names:
                    if alias.name != "*":
                        resolved = _core_target(f"ghrah.{alias.name}")
                        if resolved is not None:
                            yield resolved
                continue
            else:
                target = _core_target(node.module or "") or ""
            if target.split(".")[0] in INTERNAL_TOP_LEVEL:
                yield target
                for alias in node.names:
                    if alias.name != "*":
                        yield f"{target}.{alias.name}"


def test_internal_absolute_imports_use_ghrah_namespace() -> None:
    """Core 内部的绝对导入统一带 ghrah 前缀，不再回到裸顶层路径。"""
    violations: list[str] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in INTERNAL_TOP_LEVEL:
                    violations.append(f"{path.relative_to(PACKAGE)} -> {name}")
    assert violations == []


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
    assert "ghrah.bootstrap.application import" in entry.read_text(encoding="utf-8")


def test_old_dispatch_module_is_removed() -> None:
    assert find_spec("ghrah.project_runtime.core_actions") is None
    assert not (PACKAGE / "project_runtime" / "core_actions.py").exists()


def test_legacy_model_paths_only_reexport_adapters() -> None:
    import ghrah.model as legacy_model
    from ghrah.adapters.kernel.model_inputs import ProjectModelInputs as NewInputs
    from ghrah.adapters.model import ChatExecution as NewExecution
    from ghrah.adapters.model import ChatModel as NewModel
    from ghrah.project_runtime import model_inputs as legacy_inputs

    assert legacy_model.ChatModel is NewModel
    assert legacy_model.ChatExecution is NewExecution
    assert legacy_inputs.ProjectModelInputs is NewInputs


def test_legacy_message_provider_only_reexports_bootstrap_adapter() -> None:
    from ghrah.bootstrap.message_provider import MessageProvider as NewProvider
    from ghrah.message_management import MessageProvider as LegacyProvider

    assert LegacyProvider is NewProvider


def test_legacy_room_messages_only_reexports_bootstrap_adapter() -> None:
    from ghrah.bootstrap.room_provider import RoomProvider as NewProvider
    from ghrah.project_runtime.room_messages import RoomMessages as LegacyProvider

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


def test_executor_service_is_isolated_from_transport_and_compatibility_entry() -> None:
    """执行器服务仅依赖中性实体、端口与领域错误，装配和路由不经过兼容入口。"""
    for path in (PACKAGE / "service" / "executor").glob("*.py"):
        for target in _internal_imports(path):
            if _is_module(target, "legacy"):
                assert _is_module(target, "legacy.errors"), target
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in {
                    "ghrah_kernel",
                    "pathlib",
                    "sqlite3",
                }
            if isinstance(node, ast.Import):
                assert all(
                    item.name.split(".")[0] not in {"ghrah_kernel", "pathlib", "sqlite3"}
                    for item in node.names
                )
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "open"
    for layer in ("bootstrap", "routing", "service", "adapters"):
        for path in (PACKAGE / layer).rglob("*.py"):
            assert not any(
                _is_module(name, "executor_registry") for name in _internal_imports(path)
            ), path
    wrapper = ast.parse((PACKAGE / "executor_registry.py").read_text(encoding="utf-8"))
    classes = [node for node in wrapper.body if isinstance(node, ast.ClassDef)]
    assert [node.name for node in classes] == ["ExecutorRegistry"]
    assert {
        node.name
        for node in classes[0].body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    } == {"__init__", "lifecycle", "declare", "register"}


def test_production_management_uses_named_services_only() -> None:
    """协议解码后不得重新查找动作或构造旧 Provider。"""
    paths = [
        *(PACKAGE / "routing/facades").glob("*.py"),
        PACKAGE / "bootstrap/application.py",
        PACKAGE / "bootstrap/composition.py",
    ]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                if path.name == "application.py" and ast.unparse(node) == "self.host.invoke":
                    continue
                assert node.attr not in {"invoke", "_handlers", "dispatch", "import_action"}, (
                    path,
                    node.lineno,
                )
            if isinstance(node, ast.Call):
                name = ast.unparse(node.func).split(".")[-1]
                if name == "getattr":
                    assert isinstance(node.args[1], ast.Constant) and node.args[1].value in {
                        "value",
                        "reported_effect",
                    }, (path, node.lineno)
                assert name not in {
                    "signature",
                    "MessageProvider",
                    "RoomProvider",
                    "ProjectAgents",
                    "AbilityApi",
                    "AgentProvider",
                    "AgentManager",
                }, (path, node.lineno)


def test_management_service_dependencies_are_limited_to_domain_values() -> None:
    """指定允许重用的旧领域类型和纯函数，拒绝存储、网络与路由依赖。"""
    allowed = {
        "ghrah.legacy.ability.member_bindings": {"derived_aliases"},
        "ghrah.legacy.ability.records": {"ToolRef"},
        "ghrah.legacy.agents.service.action_chain": {"init_id", "ActionNode"},
        "ghrah.legacy.agents.service.management": {"turn_status"},
        "ghrah.legacy.chat.actor": {"MAX_REPLY_BYTES"},
        "ghrah.legacy.communication.records": {"BranchTarget", "TurnRecord", "RoomAddress"},
        "ghrah.legacy.errors": {"CoreError"},
        "ghrah.legacy.validation": {"identifier", "encoded_size"},
    }
    services = PACKAGE / "service"
    paths = [
        *(services / "agents").glob("*.py"),
        *(
            services / "ability" / name
            for name in ("access.py", "members.py", "catalog.py", "importing.py")
        ),
    ]
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                assert ast.unparse(node.func).split(".")[-1] not in {
                    "open",
                    "read_text",
                    "read_bytes",
                    "write_text",
                    "write_bytes",
                    "connect",
                }, (path, node.lineno)
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert not node.level
                modules = [node.module or ""]
            else:
                continue
            for module in modules:
                names = {alias.name for alias in node.names}
                if module.startswith("ghrah.legacy"):
                    assert names <= allowed.get(module, set()), (path, module, names)
                elif module.startswith("ghrah_kernel"):
                    assert (
                        path.name == "importing.py"
                        and module == "ghrah_kernel.provider"
                        and names <= {"ProviderFault", "ProviderResult"}
                    ), (path, module)
                elif module.startswith("ghrah."):
                    assert module.split(".")[1] in {"entity", "ports", "service"}, (path, module)
                else:
                    assert module.split(".")[0] in {
                        "json",
                        "re",
                        "asyncio",
                        "base64",
                        "binascii",
                        "collections",
                        "dataclasses",
                        "typing",
                        "time",
                        "uuid",
                    } or (path.name == "importing.py" and module in {"pathlib", "sqlite3"}), (
                        path,
                        module,
                    )
