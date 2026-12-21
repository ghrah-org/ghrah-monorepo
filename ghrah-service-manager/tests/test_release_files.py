# SPDX-License-Identifier: Apache-2.0
"""验证启动入口的制品归属检查能识别普通包和 PEP 420 命名空间包。"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from ghrah_service_manager import release_files
from ghrah_service_manager.release_files import ReleaseFiles


def _files(monkeypatch: pytest.MonkeyPatch, root: Path, entries: set[str]) -> ReleaseFiles:
    wheel = root / "component.whl"
    files = object.__new__(ReleaseFiles)
    files.modules = {wheel: (root, entries)}
    monkeypatch.setattr(files, "path", lambda value, artifact=False: wheel)
    return files


def test_regular_package_is_accepted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """普通包的模块来源位于本代 wheel 安装目录时通过检查。"""
    root = tmp_path / "site-packages"
    entries = {"demo/__init__.py", "demo/app.py"}
    files = _files(monkeypatch, root, entries)
    spec = SimpleNamespace(origin=str(root / "demo/__init__.py"))
    monkeypatch.setattr(release_files.importlib.util, "find_spec", lambda name: spec)

    files.module("wheel", "demo.app")


def test_namespace_package_is_accepted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """无 __init__.py 的命名空间包通过搜索路径和目标模块来源校验。"""
    root = tmp_path / "site-packages"
    module = "ghrah.project_runtime.core_management"
    entries = {"ghrah/project_runtime/core_management.py"}
    files = _files(monkeypatch, root, entries)
    specs = {
        "ghrah": SimpleNamespace(origin=None, submodule_search_locations=[str(root / "ghrah")]),
        module: SimpleNamespace(origin=str(root / "ghrah/project_runtime/core_management.py")),
    }
    monkeypatch.setattr(release_files.importlib.util, "find_spec", specs.__getitem__)

    files.module("wheel", module)


def test_namespace_package_from_other_location_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """导入路径未包含本代安装目录时拒绝命名空间包。"""
    root = tmp_path / "site-packages"
    module = "ghrah.project_runtime.core_management"
    files = _files(monkeypatch, root, {"ghrah/project_runtime/core_management.py"})
    specs = {
        "ghrah": SimpleNamespace(
            origin=None, submodule_search_locations=[str(tmp_path / "other" / "ghrah")]
        )
    }
    monkeypatch.setattr(release_files.importlib.util, "find_spec", specs.__getitem__)

    with pytest.raises(ValueError, match="入口包与本代不一致"):
        files.module("wheel", module)


def test_namespace_shadowed_module_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """命名空间入口模块被其他路径的同名模块覆盖时拒绝启动。"""
    root = tmp_path / "site-packages"
    module = "ghrah.project_runtime.core_management"
    files = _files(monkeypatch, root, {"ghrah/project_runtime/core_management.py"})
    specs = {
        "ghrah": SimpleNamespace(origin=None, submodule_search_locations=[str(root / "ghrah")]),
        module: SimpleNamespace(origin=str(tmp_path / "shadow/core_management.py")),
    }
    monkeypatch.setattr(release_files.importlib.util, "find_spec", specs.__getitem__)

    with pytest.raises(ValueError, match="启动模块与本代不一致"):
        files.module("wheel", module)
