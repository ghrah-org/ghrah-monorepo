"""约束 Core 新分层的依赖方向，防止适配器和路由重新渗入业务实现。"""

import ast
from collections.abc import Iterator
from importlib.util import find_spec
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "ghrah_core"
LAYERS = ("entity", "ports", "routing", "service", "adapters", "bootstrap")
LEGACY_LAYER = "legacy"
ALLOWED_INTERNAL_LAYERS = {
    "entity": frozenset({"entity"}),
    "ports": frozenset({"ports", "entity"}),
    "routing": frozenset({"routing", "entity"}),
    "service": frozenset({"service", "entity", "ports"}),
    "adapters": frozenset({"adapters", "entity", "ports"}),
}


def _module_name(path: Path) -> str:
    """把包内文件路径转换为点分模块名。"""
    parts = list(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _internal_imports(path: Path) -> Iterator[str]:
    """产出文件中指向 ghrah_core 的导入目标。"""
    module = _module_name(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package_parts = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("ghrah_core."):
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
            if target == "ghrah_core" or target.startswith("ghrah_core."):
                yield target
                for alias in node.names:
                    if alias.name != "*":
                        yield f"{target}.{alias.name}"


def test_new_layers_only_import_inward() -> None:
    violations: list[str] = []
    for layer in LAYERS:
        allowed = ALLOWED_INTERNAL_LAYERS.get(layer)
        if allowed is None:
            continue
        for path in sorted((PACKAGE / layer).rglob("*.py")):
            for target in _internal_imports(path):
                parts = target.split(".")
                imported_layer = parts[1] if len(parts) > 1 else ""
                if imported_layer == LEGACY_LAYER:
                    # 旧域尚未迁入分层；过渡期等价于原先 import ghrah.* 的外部依赖。
                    continue
                if imported_layer not in allowed:
                    relative = path.relative_to(PACKAGE)
                    violations.append(f"{relative} -> {target}")
    assert violations == []


def test_bootstrap_imports_are_explicitly_contained() -> None:
    """只有 bootstrap 可以同时接触外部 SDK、旧服务和路由装配。"""
    for path in sorted((PACKAGE / "bootstrap").glob("*.py")):
        targets = set(_internal_imports(path))
        assert not any(
            target.startswith("ghrah_core.project_runtime.core_management") for target in targets
        )
        assert not any(target.startswith("ghrah_core.runtime.") for target in targets)
        assert not any(target.startswith("ghrah_core.model.") for target in targets)
        assert not any(
            target.startswith("ghrah_core.project_runtime.model_inputs") for target in targets
        )
        assert not any(target.startswith("ghrah_core.message_management") for target in targets)
    entry = PACKAGE / "project_runtime" / "core_management.py"
    assert entry.read_text(encoding="utf-8").count("\n") < 20
    assert "ghrah_core.bootstrap.application" in entry.read_text(encoding="utf-8")


def test_old_dispatch_module_is_removed() -> None:
    assert find_spec("ghrah_core.project_runtime.core_actions") is None
    assert not (PACKAGE / "project_runtime" / "core_actions.py").exists()


def test_legacy_model_paths_only_reexport_adapters() -> None:
    from ghrah_core import model as legacy_model
    from ghrah_core.adapters.kernel.model_inputs import ProjectModelInputs as NewInputs
    from ghrah_core.adapters.model import ChatExecution as NewExecution
    from ghrah_core.adapters.model import ChatModel as NewModel
    from ghrah_core.project_runtime import model_inputs as legacy_inputs

    assert legacy_model.ChatModel is NewModel
    assert legacy_model.ChatExecution is NewExecution
    assert legacy_inputs.ProjectModelInputs is NewInputs


def test_legacy_message_provider_only_reexports_bootstrap_adapter() -> None:
    from ghrah_core.bootstrap.message_provider import MessageProvider as NewProvider
    from ghrah_core.message_management import MessageProvider as LegacyProvider

    assert LegacyProvider is NewProvider
