"""约束 ghrah-core 只保留 src 根下的单一规范布局。"""

from importlib import import_module
from importlib.util import find_spec
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"


def test_old_package_directories_are_removed() -> None:
    assert not (SRC / "ghrah").exists()
    assert not (SRC / "ghrah_core").exists()


def test_canonical_modules_live_directly_under_src() -> None:
    assert (SRC / "legacy" / "core" / "__init__.py").is_file()
    assert (SRC / "bootstrap" / "application.py").is_file()
    assert (SRC / "routing" / "routes.py").is_file()
    assert (SRC / "runtime.py").is_file()


def test_canonical_import_paths_resolve() -> None:
    modules = (
        "legacy.core",
        "legacy.agents.entity.directory",
        "legacy.agents.service.turn_service",
        "legacy.ability.access",
        "legacy.communication.records",
        "legacy.persistence.database",
        "bootstrap.application",
        "adapters.model",
        "service.messages.service",
    )
    for name in modules:
        assert import_module(name).__name__ == name


def test_removed_package_names_do_not_resolve() -> None:
    # 其他工作区包仍贡献顶层 `ghrah` 命名空间，这里约束 Core 不再向其中提供任何模块。
    assert find_spec("ghrah.core") is None
    assert find_spec("ghrah_core") is None
    for name in ("ghrah.core", "ghrah.types.results", "ghrah_core", "ghrah_core.legacy.core"):
        with pytest.raises(ModuleNotFoundError):
            import_module(name)


def test_missing_flat_modules_still_resolve_to_none() -> None:
    assert find_spec("legacy.agents.turn_executor") is None
    assert find_spec("legacy.agents.service.creation_policy") is None
