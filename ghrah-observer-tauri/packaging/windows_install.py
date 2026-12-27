# SPDX-License-Identifier: Apache-2.0
"""从安装器的临时目录发布 Windows 整包，升级失败时保留原程序。"""

import hashlib
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from zipfile import ZipFile

HOST = "ghrah-observer-tauri.exe"
MANAGED = (
    "runtime",
    "WebView2Loader.dll",
    "icon.png",
    "index.html",
    "host.json",
    "stop-ghrah.cmd",
    "Uninstall.exe",
    HOST,
)


def _verify(app: Path) -> None:
    """仅替换本产品拥有且未被改写的文件，其他顶层文件留在原处。"""
    for name in MANAGED:
        file = app / name
        if (
            file.is_symlink()
            or file.is_junction()
            or (not file.is_dir() if name == "runtime" else not file.is_file())
        ):
            raise ValueError(f"安装目录不完整或含链接，无法升级 {file}")
    host = json.loads((app / "host.json").read_bytes())
    if (
        host["host"] != HOST[:-4]
        or host["platform"] != "windows-x86_64"
        or not host["runtime_included"]
        or host["distribution"]["id"] != "ghrah"
    ):
        raise ValueError("请选择 ghrah Desktop 整包的原安装目录")
    files = dict(host["files"])
    manifest = json.loads((app / "runtime/runtime.json").read_bytes())
    files.update({"runtime/" + name: digest for name, digest in manifest["files"].items()})
    missing = set(files)
    for file in [
        *(app / name for name in MANAGED if name not in {"runtime", "Uninstall.exe", "host.json"}),
        *(app / "runtime").rglob("*"),
    ]:
        if file.is_symlink() or file.is_junction():
            raise ValueError(f"程序目录中含链接 {file}")
        if file.is_dir():
            continue
        name = file.relative_to(app).as_posix()
        if file.parent.name == "__pycache__" and file.name.endswith(".cpython-315.pyc"):
            source = file.parent.parent / (file.name.removesuffix(".cpython-315.pyc") + ".py")
            if source.relative_to(app).as_posix() in files:
                continue
        if files.get(name) != hashlib.sha256(file.read_bytes()).hexdigest():
            raise ValueError(f"发现额外文件或制品被改写 {file}")
        missing.remove(name)
    if missing:
        raise ValueError("安装目录缺少清单文件")


def _check_paths(state: Path, release: Path) -> None:
    # uv 可写入长路径，但未启用长路径的 Windows 上，服务可能无法读取同一文件。
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
    ) as key:
        try:
            if winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1:
                return
        except FileNotFoundError:
            pass
    site = (
        state
        / "instances/desktop/generations/plan-00000000000000000000/env/.venv/Lib/site-packages"
    )
    for path in (release / "packages").rglob("*.whl"):
        with ZipFile(path) as wheel:
            if any(len(str(site / name).encode("utf-16-le")) >= 520 for name in wheel.namelist()):
                raise ValueError("实例路径过长，请缩短用户数据目录或启用 Windows 长路径支持")


def _move(source: Path, target: Path) -> None:
    # 后台服务正常退出后，Windows 仍可能短暂持有解释器句柄。
    for attempt in range(31):
        try:
            source.rename(target)
            return
        except PermissionError:
            if attempt == 30:
                raise
            time.sleep(0.1)


def _publish(stage: Path, app: Path, existing: bool, apply: Callable[[], None]) -> None:
    app.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".ghrah-", dir=app))
    old, new = work / "old", work / "new"
    old.mkdir()
    try:
        shutil.copytree(stage, new)
        _verify(new)
        saved, placed = [], []
        try:
            if existing:
                for name in reversed(MANAGED):
                    _move(app / name, old / name)
                    saved.append(name)
            for name in MANAGED:
                _move(new / name, app / name)
                placed.append(name)
            apply()
        except BaseException:
            for name in reversed(placed):
                _move(app / name, new / name)
            for name in reversed(saved):
                _move(old / name, app / name)
            raise
    except BaseException:
        # 恢复也遇到文件占用时绝不能清理尚未归位的旧程序。
        if any(old.iterdir()):
            print(f"请保留备份目录以恢复旧程序 {old}", file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)
        raise
    shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    """临时解释器持有安装锁，最终环境始终引用用户选择的正式路径。"""
    import psutil

    stage = Path(__file__).resolve().parent / "app"
    sys.path.insert(0, str(stage / "runtime"))
    import runtime

    app = Path(sys.argv[1])
    if not app.is_absolute() or app.is_symlink() or app.is_junction():
        raise ValueError("安装位置必须为本地普通目录")
    app = app.resolve()
    state = runtime.data_state()
    state.mkdir(parents=True, exist_ok=True)
    base = app / "runtime/python" / Path(sys.base_prefix).name
    with runtime._install_lock(state):
        try:
            _deploy(stage, app, base, state, runtime, psutil)
        except Exception as error:
            (state / "install-error.txt").write_text(str(error), encoding="utf-8")
            raise
        (state / "install-error.txt").unlink(missing_ok=True)


def _deploy(stage: Path, app: Path, base: Path, state: Path, runtime, psutil) -> None:
    runtime.check_media(state)
    existing = app.exists() and any(app.iterdir())
    if existing:
        _verify(app)
        if any(
            p.info["exe"] and Path(p.info["exe"]) == app / HOST
            for p in psutil.process_iter(["exe"])
        ):
            raise ValueError("请先保存工作并关闭 ghrah 桌面窗口")
    _check_paths(state, stage / "runtime/release")
    status, candidate = runtime.preview(state, base)
    if (
        existing
        and status
        and not candidate
        and (app / "host.json").read_bytes() == (stage / "host.json").read_bytes()
    ):
        return
    if status and status["data"]["state"] != "stopped":
        if not existing or status["data"]["state"] != "running":
            raise ValueError("实例正在切换状态，请先正常停机")
        runtime.stop(state)
    runtime.ROOT = app / "runtime"

    def apply() -> None:
        try:
            runtime.install(state, base)
        except Exception:
            # 回执丢失时，先确认工具链是否已经提交切换。
            current = state / "instances/desktop/current"
            if not candidate or current.resolve().name != candidate:
                raise
            if runtime._generation(runtime._cli(state, "status")) != candidate:
                raise

    _publish(stage, app, existing, apply)


if __name__ == "__main__":
    main()
