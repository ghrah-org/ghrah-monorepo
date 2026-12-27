# SPDX-License-Identifier: Apache-2.0
"""发布和接收独立宿主、基础环境。摘要必须来自调用者信任的发行锁。"""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST = "ghrah-observer-tauri"
WINDOWS = "windows-x86_64"
LINUX = "linux-x86_64"
CONTRACT = {"entry": "/desktop", "editor": 1, "runtime": 1, "python": "3.15.2"}


def sha(file: Path) -> str:
    """计算普通文件的内容标识。"""
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def target() -> str:
    """只接受已经提供启动和恢复入口的平台。"""
    if platform.machine().lower() in {"x86_64", "amd64"}:
        if sys.platform == "linux":
            return LINUX
        if os.name == "nt":
            return WINDOWS
    raise ValueError("此平台尚不支持本地桌面更新")


def _inventory(root: Path, system: str) -> tuple[dict, int]:
    files = {}
    size = 0
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise ValueError(f"只接受普通目录 {root}")
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            link = os.readlink(path)
            if system != LINUX or os.path.isabs(link) or not path.resolve().is_relative_to(root):
                raise ValueError(f"链接越界 {name}")
            files[name] = {"link": link}
        elif path.is_junction():
            raise ValueError(f"不允许目录联接 {name}")
        elif path.is_file():
            files[name] = sha(path)
            size += path.stat().st_size
        elif not path.is_dir():
            raise ValueError(f"不允许特殊文件 {name}")
    return files, size


def _identity(files: dict, group: str) -> str:
    subset = {}
    for name, value in files.items():
        part = "tools"
        if name.startswith("python/") and "/site-packages/" not in name:
            part = "python"
        elif name in {"bin/uv", "bin/uv.exe"}:
            part = "uv"
        elif name.startswith("wheels/"):
            part = "wheels"
        if part == group:
            subset[name] = value
    if not subset:
        raise ValueError(f"缺少基础环境成员 {group}")
    return hashlib.sha256(json.dumps(subset, sort_keys=True).encode()).hexdigest()


def _base(root: Path, system: str, source: Path, tools: Path) -> dict:
    windows = system == WINDOWS
    for name in ("python", "bin", "wheels"):
        shutil.copytree(
            source / name,
            root / name,
            symlinks=True,
            ignore=shutil.ignore_patterns(
                "__pycache__",
                "*.pyc",
                "ghrah_toolchain",
                "ghrah_toolchain-*.dist-info",
                "mei",
                "mei-*.dist-info",
            ),
        )
    _inventory(root, system)
    prefix = "cpython-3.15.2-" + ("windows-x86_64-none" if windows else "linux-x86_64-gnu")
    site = root / "python" / prefix / ("Lib" if windows else "lib/python3.15") / "site-packages"
    if not site.is_dir():
        raise ValueError("基础解释器与目标不符")
    wheels = []
    versions = {}
    for name in ("ghrah_toolchain", "mei"):
        (wheel,) = tools.glob(f"{name}-*-py3-none-any.whl")
        wheels.append(wheel)
        versions[name] = {"version": wheel.name.split("-")[1], "sha256": sha(wheel)}
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-config",
            "--no-cache",
            "--no-index",
            "--no-deps",
            "--link-mode",
            "copy",
            "--target",
            site,
            "--python",
            sys.executable,
            *wheels,
        ],
        check=True,
    )
    for name in ("bin", "Scripts"):
        if (site / name).exists():
            shutil.rmtree(site / name)
    for name in versions:
        for metadata in site.glob(f"{name}-*.dist-info"):
            for generated in ("direct_url.json", "uv_cache.json"):
                (metadata / generated).unlink(missing_ok=True)
    shutil.copy2(HERE / "runtime.py", root / "runtime.py")
    return versions


def export(out: Path, system: str, part: str, source: Path, tools: Path | None) -> None:
    """从已构建的原生目录导出单个独立制品，或导出外部接管程序。"""
    out.mkdir()
    if part == "launcher":
        script = "desktop-update.cmd" if system == WINDOWS else "desktop-update"
        for name in (
            script,
            "desktop_update.py",
            "desktop_payload.py",
            "desktop_session.py",
            "runtime.py",
        ):
            shutil.copy2(HERE / name, out / name)
        return
    root = out / "payload"
    root.mkdir()
    if part == "host":
        names = [HOST + ".exe", "WebView2Loader.dll"] if system == WINDOWS else [HOST]
        for name in names:
            shutil.copy2(source / name, root / name)
        spec = tomllib.loads((HERE.parent / "src-tauri/Cargo.toml").read_text(encoding="utf8"))
        identity = {"version": spec["package"]["version"], "binary": sha(root / names[0])}
    elif part == "base" and tools:
        identity = _base(root, system, source, tools)
    else:
        raise ValueError("基础环境需同时指定 --runtime 与 --tools")
    files, size = _inventory(root, system)
    if part == "base":
        identity["groups"] = {k: _identity(files, k) for k in ("python", "uv", "tools", "wheels")}
    manifest = out / "part.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": 1,
                "part": part,
                "platform": system,
                "contract": CONTRACT,
                "identity": identity,
                "size": size,
                "files": files,
            },
            indent=2,
        )
        + "\n",
        encoding="utf8",
    )
    print(sha(manifest), part)


def verify(folder: Path, part: str, pin: str, *, installed: bool = False) -> dict:
    """验证全部文件、链接目标和兼容接口，拒绝缺项与未登记的程序。"""
    manifest = folder / "part.json"
    if (
        folder.is_symlink()
        or folder.is_junction()
        or manifest.is_symlink()
        or not re.fullmatch("[0-9a-f]{64}", pin)
        or sha(manifest) != pin
    ):
        raise ValueError(f"{part} 发行摘要不匹配")
    doc = json.loads(manifest.read_bytes())
    if (
        doc["schema"] != 1
        or doc["platform"] != target()
        or doc["part"] != part
        or doc["contract"] != CONTRACT
    ):
        raise ValueError(f"{part} 与本机或宿主接口不兼容")
    root = folder / "payload"
    files, size = _inventory(root, target())
    caches = []
    if installed and part == "base":
        # 旧版子进程使用 -I，可能忽略 PYTHONDONTWRITEBYTECODE。额外字节码不能作为
        # 可信代码执行。仅在已安装的槽位隔离同源缓存，外部交付物仍须逐文件相符。
        for name in files.keys() - doc["files"].keys():
            path = root / name
            suffix = ".cpython-315.pyc"
            source = path.parent.parent / (path.name.removesuffix(suffix) + ".py")
            if (
                name.startswith("python/")
                and path.parent.name == "__pycache__"
                and path.name.endswith(suffix)
                and isinstance(files[name], str)
                and source.relative_to(root).as_posix() in doc["files"]
            ):
                caches.append(path)
                size -= path.stat().st_size
                del files[name]
    if (files, size) != (doc["files"], doc["size"]):
        raise ValueError(f"{part} 制品内容与清单不符")
    if caches:
        quarantine = Path(tempfile.mkdtemp(prefix="cache-", dir=folder))
        for index, path in enumerate(caches):
            path.rename(quarantine / str(index))
    return {"sha256": pin, "identity": doc["identity"], "size": doc["size"]}


def slot(state: Path, part: str, pin: str) -> Path:
    """槽位由完整摘要确定，路径缩短后仍校验完整摘要。"""
    if part not in {"host", "base"} or not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("非法程序槽位")
    parent = state.parent / "slots"
    if parent.is_symlink() or parent.is_junction():
        raise ValueError("槽位目录不能是链接")
    return parent / (part[0] + pin[:20])


def stage(state: Path, source: Path, part: str, record: dict) -> None:
    """先核对源，再于同一文件系统暂存、复核和发布。不覆盖任何旧目录。"""
    pin = record["sha256"]
    dest = slot(state, part, pin)
    if dest.exists():
        verify(dest, part, pin, installed=True)
        return
    dest.parent.mkdir(exist_ok=True)
    if shutil.disk_usage(dest.parent).free < record["size"]:
        raise ValueError("没有足够空间暂存桌面制品")
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        tmp = Path(temp) / "new"
        tmp.mkdir()
        shutil.copyfile(source / "part.json", tmp / "part.json")
        shutil.copytree(source / "payload", tmp / "payload", symlinks=True)
        verify(tmp, part, pin)
        tmp.rename(dest)
