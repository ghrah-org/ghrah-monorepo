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


def test_package_file_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows 按只读属性检查，所有平台仍核实内容和表内合法模式。"""
    import hashlib
    import os

    from ghrah_service_manager import package_runtime

    path = tmp_path / "data"
    path.write_bytes(b"ok")
    row = dict(path="data", size=2, sha256=hashlib.sha256(b"ok").hexdigest(), mode=0o644)
    if os.name == "posix":
        path.chmod(0o666)
        with pytest.raises(ValueError, match="模式"):
            package_runtime._files(tmp_path, [row])
    monkeypatch.setattr(package_runtime, "os", SimpleNamespace(name="nt"))
    assert package_runtime._files(tmp_path, [row]) == {"data"}
    with pytest.raises(ValueError, match="模式"):
        package_runtime._files(tmp_path, [dict(row, mode=0o666)])
    path.write_bytes(b"no")
    with pytest.raises(ValueError, match="摘要"):
        package_runtime._files(tmp_path, [row])
    path.write_bytes(b"ok")
    path.chmod(0o444)
    try:
        with pytest.raises(ValueError, match="模式"):
            package_runtime._files(tmp_path, [row])
    finally:
        path.chmod(0o644)


@pytest.mark.parametrize(
    "unsafe",
    [
        "../data",
        "/data",
        "dir/../data",
        "C:/data",
        "dir\\data",
        "./data",
        "dir//data",
        "file:stream",
    ],
)
def test_paths_cannot_leave_generation(tmp_path, unsafe):
    with pytest.raises(ValueError, match="代内相对路径"):
        release_files.release_path(tmp_path, unsafe)


def test_package_rejects_directory_links(tmp_path):
    """在真实宿主创建目录链接，Windows 使用无需开发者模式的目录联接。"""
    import os
    import subprocess

    from ghrah_service_manager import package_runtime

    package = tmp_path / "package"
    package.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = package / "linked"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", link, outside], check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="禁止链接"):
        package_runtime._files(package, [])
    with pytest.raises(ValueError, match="越界"):
        release_files.release_path(package, "linked/data")


def test_package_inventory_checks_each_file(tmp_path):
    """模式合法时仍独立核对大小、摘要、重复项与未登记文件。"""
    import hashlib

    from ghrah_service_manager import package_runtime

    path = tmp_path / "data"
    path.write_bytes(b"ok")
    path.chmod(0o644)
    row = dict(path="data", size=2, sha256=hashlib.sha256(b"ok").hexdigest(), mode=0o644)
    assert package_runtime._files(tmp_path, [row]) == {"data"}
    for table in (
        [],
        [row, row],
        [dict(row, sha256="0" * 64)],
        [dict(row, size=3)],
        [dict(row, mode=0o600)],
        [dict(row, path="../data")],
    ):
        with pytest.raises(ValueError):
            package_runtime._files(tmp_path, table)
