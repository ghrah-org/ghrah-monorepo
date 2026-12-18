"""约束 ghrah 旧包只保留导入兼容，实现统一归入 ghrah_core。"""

from importlib import import_module
from importlib.util import find_spec
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def test_old_package_contains_only_compatibility_shim() -> None:
    shim = SRC / "ghrah"
    files = sorted(
        path.relative_to(shim) for path in shim.rglob("*.py") if "__pycache__" not in path.parts
    )
    assert files == [Path("__init__.py")]


def test_old_import_paths_resolve_to_same_canonical_modules() -> None:
    pairs = (
        ("ghrah.core", "ghrah_core.legacy.core"),
        (
            "ghrah.agents.entity.directory",
            "ghrah_core.legacy.agents.entity.directory",
        ),
        (
            "ghrah.agents.service.turn_service",
            "ghrah_core.legacy.agents.service.turn_service",
        ),
        ("ghrah.ability.access", "ghrah_core.legacy.ability.access"),
        ("ghrah.communication.records", "ghrah_core.legacy.communication.records"),
        ("ghrah.persistence.database", "ghrah_core.legacy.persistence.database"),
    )
    for old_name, canonical_name in pairs:
        assert import_module(old_name) is import_module(canonical_name)


def test_missing_old_module_still_resolves_to_none() -> None:
    assert find_spec("ghrah.agents.turn_executor") is None
    assert find_spec("ghrah.agents.service.creation_policy") is None
