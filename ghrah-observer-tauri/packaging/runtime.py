# SPDX-License-Identifier: Apache-2.0
"""使用随包的 Python 与 ghrah 工具链管理桌面专属实例。"""

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from packaging.version import Version

ROOT = Path(__file__).resolve().parent
INSTANCE = "desktop"
PYTHON = sys.executable


def _environment(state: Path) -> dict[str, str]:
    home = state / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GHRAH_", "UV_", "PYTHON", "PIP_", "VIRTUAL_ENV", "CONDA_"))
    }
    env.update(
        HOME=str(home),
        GHRAH_HOME=str(state / "instances"),
        PATH=os.pathsep.join([str(ROOT / "bin"), "/usr/bin", "/bin"]),
        UV_NO_CONFIG="1",
        UV_OFFLINE="1",
        UV_NO_INDEX="1",
        UV_PYTHON_DOWNLOADS="never",
        UV_PYTHON_INSTALL_DIR=str(ROOT / "python"),
        UV_FIND_LINKS=(ROOT / "wheels").as_uri(),
        UV_CACHE_DIR=str(state / "cache"),
        UV_LINK_MODE="copy",
        PYTHONNOUSERSITE="1",
        PYTHONSAFEPATH="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    if os.name == "nt":
        system = Path(os.environ["SystemRoot"])
        env.update(
            PATH=os.pathsep.join(map(str, [ROOT / "bin", system / "System32", system])),
            UV_PYTHON_PREFERENCE="only-managed",
            USERPROFILE=str(home),
            PYTHONUTF8="1",
        )
    return env


def _cli(state: Path, action: str, *extra: str) -> dict:
    command = [PYTHON, "-I", "-B", "-m", "ghrah_toolchain", "distro", action, INSTANCE]
    result = subprocess.run(
        [*command, *extra, "--json"],
        env=_environment(state),
        cwd=state,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        check=True,
        timeout=300 if action in {"install", "update", "local-update"} else 10,
    )
    receipt = json.loads(result.stdout)
    if receipt["schema"] != 1 or receipt["scope"] != "user" or receipt["data"]["name"] != INSTANCE:
        raise ValueError("工具链返回了其他实例或未知格式的回执")
    return receipt


def _generation(status: dict) -> str:
    installation = status["data"]["installation"]
    generation = installation.get("generation")
    if installation["state"] != "ready" or not isinstance(generation, str) or not generation:
        raise ValueError("当前实例安装不完整，拒绝覆盖，请检查工具链状态")
    return generation


def _profile(plan: dict) -> tuple[Version, int]:
    profile = plan["assembly"]["profile"]
    if (
        plan["schema"] != 3
        or plan["id"] != "ghrah"
        or profile["id"] != plan["id"]
        or profile["version"] != plan["version"]
        or type(profile["revision"]) is not int
        or profile["revision"] < 1
        or "observer" not in plan["boot"]
    ):
        raise ValueError("需要包含 Observer 的正式 ghrah 组合包")
    return Version(profile["version"]), profile["revision"]


def _check_upgrade(current: Path, release: Path) -> None:
    old = json.loads((current / "runtime-plan.json").read_bytes())
    new = json.loads((release / "runtime-plan.json").read_bytes())
    if old["target"] != new["target"] or _profile(new) <= _profile(old):
        raise ValueError("拒绝跨平台、降级或同修订不同内容的安装")


def preview(state: Path, base: Path | None = None) -> tuple[dict | None, str | None]:
    """只读核对旧实例和候选，返回原状态与待切换的安装代。"""
    root = state / "instances" / INSTANCE
    if root.is_symlink() or root.is_junction():
        raise ValueError("专用实例目录不能是链接")
    if not root.exists():
        return None, None
    status = _cli(state, "status")
    generation = _generation(status)
    current = root / "current"
    if base is not None:
        config = current / "env/.venv/pyvenv.cfg"
        home = next(
            (
                line[7:]
                for line in config.read_text(encoding="utf-8").splitlines()
                if line.startswith("home = ")
            ),
            "",
        )
        if not home or Path(home).resolve() != base.resolve():
            raise ValueError(f"已有实例依赖原解释器 {home}，请在原目录升级")
    release = ROOT / "release"
    check = _cli(state, "update", "--release", str(release), "--check")["data"]
    if check["current"] != generation or not check["candidate"]:
        raise ValueError("升级预检期间实例已改变")
    if check["candidate"] == generation:
        return status, None
    _check_upgrade(current, release)
    return status, check["candidate"]


def check_media(state: Path) -> None:
    """独立更新接管后，原整包仍提供实例引用的解释器和修复入口。"""
    record = state / "desktop-update.json"
    if record.is_symlink() or record.is_junction():
        raise ValueError("无法核实桌面更新状态")
    if record.exists():
        doc = json.loads(record.read_bytes())
        if doc["pending"] or doc["active"]["host"] or doc["active"]["base"]:
            raise ValueError("桌面已由独立启动器接管，请使用原启动器更新或恢复，保留被引用的解释器")


def install(state: Path, base: Path | None = None) -> dict:
    """首装或切换已停机的专用实例。工具链负责快照和安装代切换。"""
    check_media(state)
    status, candidate = preview(state, base)
    if status:
        if not candidate:
            return status
        if status["data"]["state"] != "stopped":
            raise ValueError("请先保存工作并停止桌面实例，再运行升级安装")
    action = "update" if status else "install"
    result = _cli(state, action, "--release", str(ROOT / "release"))
    status = _cli(state, "status")
    generation = _generation(status)
    if generation != result["data"]["generation"] or (candidate and generation != candidate):
        raise ValueError("安装回执与当前安装代不一致")
    return status


def connect(state: Path) -> dict:
    """按当前安装代启动或连接，返回原始实时回执供宿主核验。"""
    status = _cli(state, "status")
    generation = _generation(status)
    if status["data"]["state"] == "stopped":
        status = _cli(state, "start", "--version", generation)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        data = status["data"]
        if data["state"] not in {"running", "starting"} or data["generation"] != generation:
            raise ValueError("实例未能启动或已换代，请查看实例日志")
        if data.get("init", {}).get("live") and data.get("addresses", {}).get("observer"):
            if _generation(status) != generation:
                raise ValueError("等待连接时安装代已改变")
            return status
        time.sleep(0.4)
        status = _cli(state, "status")
    raise TimeoutError("等待 Observer 超时，请检查实例日志")


def _sockets(state: Path) -> str:
    """进入独立用户命名空间前，记录已有 Observer 持有的套接字，供窗口核对。"""
    status = _cli(state, "status")["data"]
    init = status.get("init", {})
    if not init.get("live"):
        return ""
    pid = init["services"].get("observer", {}).get("pid")
    if type(pid) is not int or pid <= 0:
        return ""
    sockets = []
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            link = os.readlink(fd)
        except FileNotFoundError:
            continue
        if link.startswith("socket:["):
            sockets.append(f"{pid}:{link}")
    return ",".join(sockets)


@contextmanager
def _install_lock(state: Path) -> Iterator[None]:
    with (state / "install.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def data_state() -> Path:
    """从用户环境定位桌面私有状态目录。"""
    data = (
        Path(os.environ["LOCALAPPDATA"])
        if os.name == "nt"
        else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    )
    if not data.is_absolute():
        raise ValueError("用户数据目录必须为绝对路径")
    return data / "ghrah-observer-desktop/state"


def stop(state: Path) -> dict:
    """请求正常停机，未收到已停止回执时拒绝继续。"""
    subprocess.run(
        [PYTHON, "-I", "-B", "-m", "ghrah_toolchain", "distro", "stop", INSTANCE],
        env=_environment(state),
        cwd=state,
        check=True,
        timeout=30,
        stdout=sys.stderr,
    )
    result = _cli(state, "status")
    if result["data"]["state"] != "stopped":
        raise ValueError("工具链未确认停机")
    return result


def main() -> None:
    """限定桌面专用实例的工具链调用，安装与打开分开执行。"""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["install", "open", "status", "stop", "sockets", "check-stopped"]
    )
    args = parser.parse_args()
    os.umask(0o077)
    state = data_state()
    if args.action == "sockets":
        print(_sockets(state))
        return
    if args.action == "install":
        state.mkdir(parents=True, exist_ok=True)
        with _install_lock(state):
            result = install(state, Path(sys.base_prefix) if os.name == "nt" else None)
    elif args.action == "open":
        with _install_lock(state):
            result = connect(state)
    elif args.action == "stop":
        result = stop(state)
    else:
        result = _cli(state, "status")
        if args.action == "check-stopped":
            check_media(state)
            if result["data"]["state"] != "stopped":
                raise ValueError("实例仍在运行，请先停机")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
