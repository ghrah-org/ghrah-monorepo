"""约束包内置 Ability 的清单、代码和处理器映射位于同一模块并对齐。"""

from contextlib import closing
from importlib.util import find_spec
from pathlib import Path

import yaml
from ghrah.builtin_abilities import BUILTIN_ROOT, core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.core import open_core

EXPECTED_PACKAGES = {
    "skill": ("ghrah.skill", "0.1.0"),
    "core_payload": ("ghrah.core", "0.5.0"),
    "ability_builder": ("ghrah.ability-builder", "0.1.1"),
    "cluster": ("ghrah.cluster", "0.1.0"),
    "core": ("ghrah.core", "0.1.0"),
    "core_managed_discovery": ("ghrah.core", "0.2.0"),
    "core_skill_script": ("ghrah.core", "0.3.0"),
    "core_turn_actions": ("ghrah.core", "0.4.0"),
    "human_input": ("ghrah.human_input", "0.1.0"),
    "project_message": ("ghrah.project_message", "0.2.0"),
}
EXPECTED_OPERATION_FILES = {
    "skill": {"search_skills", "load_skill"},
    "core_payload": {"read_payload"},
    "core": {
        "branch_info",
        "describe_tool",
        "end_task",
        "load_skill",
        "search_tools",
    },
    "core_managed_discovery": {
        "describe_tool",
        "execute_tool",
        "load_skill",
        "search_skills",
        "search_tools",
    },
    "core_skill_script": {"run_script"},
    "core_turn_actions": {"bind_member", "unbind_member"},
    "human_input": {"ask"},
    "project_message": {"send"},
}
EXPECTED_HANDLER_REFS = {
    ToolRef("ghrah.skill", "0.1.0", "search_skills"),
    ToolRef("ghrah.skill", "0.1.0", "load_skill"),
    ToolRef("ghrah.core", "0.5.0", "read_payload"),
    ToolRef("ghrah.core", "0.1.0", "branch_info"),
    ToolRef("ghrah.core", "0.1.0", "describe_tool"),
    ToolRef("ghrah.core", "0.1.0", "end_task"),
    ToolRef("ghrah.core", "0.1.0", "load_skill"),
    ToolRef("ghrah.core", "0.1.0", "search_tools"),
    ToolRef("ghrah.core", "0.2.0", "describe_tool"),
    ToolRef("ghrah.core", "0.2.0", "execute_tool"),
    ToolRef("ghrah.core", "0.2.0", "load_skill"),
    ToolRef("ghrah.core", "0.2.0", "search_skills"),
    ToolRef("ghrah.core", "0.2.0", "search_tools"),
    ToolRef("ghrah.human_input", "0.1.0", "ask"),
}


def _package_name(identity: dict[str, str]) -> str:
    """把清单 identity 转换为完整包名。"""
    return f"{identity['namespace']}.{identity['name']}"


def _package_directory(package: str, version: str) -> Path:
    """按完整包名与版本定位清单目录，找不到时让断言失败。"""
    entries = [
        entry
        for entry, (full_name, package_version) in EXPECTED_PACKAGES.items()
        if full_name == package and package_version == version
    ]
    assert len(entries) == 1, (package, version)
    return BUILTIN_ROOT / entries[0]


def test_builtin_packages_co_locate_manifests_and_implementations() -> None:
    # 源码与 wheel 都须从同一份 Core 装配目录加载内置实现和资源。
    application = find_spec("ghrah.bootstrap.application")
    assert application is not None and application.origin
    package = Path(application.origin).resolve().parents[1]
    assert package.name == "ghrah"
    assert BUILTIN_ROOT == package / "builtin_abilities"
    assert (Path(__file__).resolve().parents[1] / "src" / "ghrah" / "builtin_abilities").is_dir()
    directories = {
        path.name
        for path in BUILTIN_ROOT.iterdir()
        if path.is_dir() and not path.name.startswith("__") and path.name != "__pycache__"
    }
    assert directories == set(EXPECTED_PACKAGES)
    for entry, (full_name, version) in EXPECTED_PACKAGES.items():
        directory = BUILTIN_ROOT / entry
        manifest = yaml.safe_load((directory / "ability.yaml").read_text(encoding="utf-8"))
        assert _package_name(manifest["identity"]) == full_name
        assert manifest["identity"]["version"] == version
        assert (directory / "__init__.py").is_file()


def test_builtin_operation_modules_match_expected_files() -> None:
    for entry, expected in EXPECTED_OPERATION_FILES.items():
        operations = BUILTIN_ROOT / entry / "operations"
        actual = {
            path.stem
            for path in operations.glob("*.py")
            if path.name != "__init__.py" and not path.name.startswith("_")
        }
        assert actual == expected, entry


def test_builtin_handlers_have_colocated_operation_files(tmp_path: Path) -> None:
    with (
        open_core(tmp_path / "core.sqlite3") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        handlers = core_tools(core, library)
    assert set(handlers) == EXPECTED_HANDLER_REFS
    for ref in handlers:
        directory = _package_directory(ref.package, ref.version)
        assert (directory / "operations" / f"{ref.member}.py").is_file(), ref


def test_old_builtin_package_path_is_removed() -> None:
    assert find_spec("ghrah.legacy.ability.builtin") is None
    assert not (BUILTIN_ROOT.parent / "legacy" / "ability" / "builtin").exists()
