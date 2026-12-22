"""约束 ghrah-core 的源码与导入路径统一收口在 ``ghrah`` 命名空间下。"""

from importlib import import_module
from importlib.util import find_spec
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
PACKAGE = SRC / "ghrah"
OLD_FLAT_ROOTS = (
    "ability_management",
    "ability_packages",
    "adapters",
    "agent_management",
    "bootstrap",
    "builtin_abilities",
    "entity",
    "executor_registry",
    "legacy",
    "message_management",
    "model",
    "ports",
    "project_runtime",
    "routing",
    "runtime",
    "service",
)


def test_src_only_contains_ghrah_namespace_and_old_roots_are_removed() -> None:
    """源码根只保留 ghrah 命名空间，旧顶层包和模块不再存在。"""
    assert PACKAGE.is_dir()
    assert not (PACKAGE / "__init__.py").exists()
    for name in OLD_FLAT_ROOTS:
        assert not (SRC / name).exists(), name
        assert not (SRC / f"{name}.py").exists(), name
    assert not (SRC / "ghrah_core").exists()


def test_canonical_modules_live_under_src_ghrah() -> None:
    """各分层与兼容模块位于 src/ghrah 下且资源随包迁移。"""
    assert (PACKAGE / "legacy" / "core" / "__init__.py").is_file()
    assert (PACKAGE / "bootstrap" / "application.py").is_file()
    assert (PACKAGE / "routing" / "routes.py").is_file()
    assert (PACKAGE / "minimal_agent.py").is_file()
    assert (PACKAGE / "builtin_abilities" / "core" / "ability.yaml").is_file()


def test_canonical_import_paths_resolve() -> None:
    """Core 公共模块与根模块均可通过 ghrah 前缀导入。"""
    modules = (
        "ghrah.minimal_agent",
        "ghrah.model",
        "ghrah.legacy.core",
        "ghrah.legacy.agents.entity.directory",
        "ghrah.legacy.agents.service.turn_service",
        "ghrah.legacy.ability.access",
        "ghrah.legacy.communication.records",
        "ghrah.legacy.persistence.database",
        "ghrah.bootstrap.application",
        "ghrah.adapters.model",
        "ghrah.service.messages.service",
        "ghrah.project_runtime.core_management",
        "ghrah.builtin_abilities",
        "ghrah.ability_packages",
    )
    for name in modules:
        assert import_module(name).__name__ == name


def test_old_bare_and_removed_import_paths_do_not_resolve() -> None:
    """旧的无命名空间导入与历史包名不再由 Core 提供。"""
    for name in (
        "legacy.core",
        "project_runtime.core_management",
        "bootstrap.application",
        "service.messages.service",
        "ability_management.ability_api",
        "ghrah.runtime",
        "ghrah.core",
        "ghrah.types.results",
        "ghrah_core",
        "ghrah_core.legacy.core",
    ):
        with pytest.raises(ModuleNotFoundError):
            import_module(name)
    for name in OLD_FLAT_ROOTS:
        with pytest.raises(ModuleNotFoundError):
            import_module(name)


def test_missing_flat_modules_still_resolve_to_none() -> None:
    """已删除的旧平铺模块即使加上新前缀也不会重新出现。"""
    assert find_spec("ghrah.legacy.agents.turn_executor") is None
    assert find_spec("ghrah.legacy.agents.service.creation_policy") is None
    assert find_spec("ghrah.project_runtime.core_actions") is None
    assert find_spec("ghrah.legacy.ability.builtin") is None
