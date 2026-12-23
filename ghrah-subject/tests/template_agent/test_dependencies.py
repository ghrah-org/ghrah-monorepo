"""检查业务依赖方向，包括函数内部、类型检查块和延迟注解。"""

import ast
import re
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "src/ghrah_subject"
ALLOWED = {
    "entity": {"entity"},
    "service": {"entity", "service", "asyncio", "contextlib", "base64"},
    "routing": {"entity", "service", "routing", "pydantic", "serialization"},
}
COMMON = {
    "dataclasses",
    "enum",
    "collections",
    "functools",
    "inspect",
    "types",
    "typing",
    "json",
    "math",
    "re",
}


def _violations(source: str, package: str, layer: str) -> list[str]:
    modules = []
    issues = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = resolve_name("." * node.level + (node.module or ""), package)
            modules.extend(f"{target}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] in {
            "__import__",
            "import_module",
        }:
            issues.append(ast.unparse(node))
        if isinstance(node, (ast.arg, ast.AnnAssign, ast.FunctionDef, ast.AsyncFunctionDef)):
            annotation = (
                node.returns
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                else node.annotation
            )
            if (
                layer == "adapters"
                and annotation
                and re.search(r"\b(routing|bootstrap)\b", ast.unparse(annotation))
            ):
                issues.append(ast.unparse(annotation))
            elif (
                layer != "adapters"
                and annotation
                and re.search(
                    r"\b(ProviderContext|ProviderResult|KernelClient|sqlite3|agentconf|ghrah_kernel|ghrah_core|adapters|bootstrap|template_store)\b",
                    ast.unparse(annotation),
                )
            ):
                issues.append(ast.unparse(annotation))
    for name in modules:
        key = name.removeprefix("ghrah_subject.").split(".")[0]
        if layer == "adapters":
            if key in {"routing", "bootstrap"}:
                issues.append(name)
        elif key not in COMMON | ALLOWED[layer]:
            issues.append(name)
    return issues


@pytest.mark.parametrize("layer", ALLOWED)
def test_layers_are_independent_of_database_and_host(layer):
    files = list((ROOT / layer).rglob("*.py"))
    assert files
    for path in files:
        package = ".".join(("ghrah_subject", *path.parent.relative_to(ROOT).parts))
        assert not _violations(path.read_text(), package, layer), path


@pytest.mark.parametrize(
    "source",
    [
        "from ghrah_kernel.context import ProviderContext",
        "def read(): import sqlite3",
        "if TYPE_CHECKING: from ...adapters import agentconf",
        "def read(ctx: 'list[ProviderContext]'): pass",
        "value: 'ghrah_subject.adapters.persistence.Reader'",
        "__import__('sqlite3')",
        "from ...routing import dispatch",
        "from ...rooms import Rooms",
        "from ...room_members import RoomMembers",
        "from ...room_chat import RoomChat",
    ],
)
def test_guard_detects_forbidden_dependencies(source):
    assert _violations(source, "ghrah_subject.service.templates", "service")


def test_adapters_do_not_import_dispatch_or_bootstrap():
    files = [*(ROOT / "adapters").rglob("*.py"), ROOT / "agent_store.py"]
    violations = {}
    for path in files:
        package = ".".join(("ghrah_subject", *path.parent.relative_to(ROOT).parts))
        if errors := _violations(path.read_text(), package, "adapters"):
            violations[str(path.relative_to(ROOT))] = errors
    assert not violations, violations


@pytest.mark.parametrize(
    "source",
    [
        "from ...routing.template_models import encode",
        "if TYPE_CHECKING: from ...bootstrap import composition",
        "def read(): import ghrah_subject.routing.dispatch",
        "value: 'ghrah_subject.bootstrap.composition.Type'",
    ],
)
def test_adapter_guard_rejects_host_and_routing_even_in_nested_imports(source):
    assert _violations(source, "ghrah_subject.adapters.persistence", "adapters")


def test_shared_codec_is_independent_of_entry_and_storage():
    source = (ROOT / "serialization.py").read_text()
    assert not _violations(source, "ghrah_subject", "routing")
    assert not _violations(source, "ghrah_subject", "adapters")


def test_generic_dispatch_has_no_domain_specific_decoding():
    source = (ROOT / "routing/dispatch.py").read_text()
    imports = {
        node.module for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)
    }
    assert not {"template_models", "entity.template_dto", "entity.template_config"} & imports
    assert not _violations(
        "from ..serialization import strict_decode", "ghrah_subject.routing", "routing"
    )
    assert _violations(
        "from ..adapters.persistence import Reader", "ghrah_subject.routing", "routing"
    )
