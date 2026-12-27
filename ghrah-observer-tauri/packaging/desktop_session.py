# SPDX-License-Identifier: Apache-2.0
"""只通过指定的解释器、工具链与已验收的本机 Observer 打开桌面。"""

import json
import os
import subprocess
from pathlib import Path

import runtime
from desktop_payload import CONTRACT, HOST, sha, slot, target, verify

BINARY = HOST + (".exe" if os.name == "nt" else "")
PYTHON = "python/cpython-3.15.2-windows-x86_64-none/python.exe" if os.name == "nt" else "bin/python"


def original(app: Path) -> dict:
    """接管时固定原安装位置与宿主身份，保留解释器和安装器管理的全部文件。"""
    data = json.loads((app / "host.json").read_bytes())
    if (
        data["host"] != HOST
        or data["platform"] != target()
        or data["entry"] != "/desktop"
        or data["files"][BINARY] != sha(app / BINARY)
    ):
        raise ValueError("原安装与本机桌面宿主回执不符")
    return {"app": str(app), "version": data["version"], "binary": data["files"][BINARY]}


def _path(state: Path, selection: dict, part: str, fallback: Path) -> Path:
    entry = selection[part]
    if entry is None:
        return fallback
    folder = slot(state, part, entry["sha256"])
    if verify(folder, part, entry["sha256"], installed=True) != entry:
        raise ValueError("槽位身份与最后一次回执不符")
    return folder / "payload"


class Session:
    """一次操作只管理 desktop 实例。服务和窗口共用同一基础环境。"""

    def __init__(
        self, state: Path, app: Path, selection: dict, preview: dict | None = None
    ) -> None:
        self.state = state
        self.app = app
        self.selection = selection
        inputs = preview or {}
        self.host = (inputs.get("host") or _path(state, selection, "host", app)) / BINARY
        self.base = inputs.get("base") or _path(
            state, selection, "base", app / "runtime" if os.name == "nt" else app
        )
        if selection["base"] and not selection["host"]:
            raise ValueError("原宿主只支持内置基础环境，请先接管宿主")
        if not (self.base / PYTHON).is_file():
            raise ValueError("未找到对应的基础解释器")
        self.bind()

    def bind(self) -> None:
        """复用整包的环境隔离和实例校验，所有命令均使用本次选中的工具链。"""
        runtime.ROOT = self.base
        runtime.PYTHON = str(self.base / PYTHON)

    def status(self) -> dict:
        """读取活动代及进程状态。"""
        self.bind()
        return runtime._cli(self.state, "status")

    def update(self, *args: str) -> dict:
        """转交工具链执行包重放、切换、查询、确认或恢复。"""
        self.bind()
        return runtime._cli(self.state, "local-update", *args)["data"]

    def _host_command(self, *args: str) -> list:
        command = [self.host, *args]
        webkit = self.app / "webkit"
        if (
            os.name != "nt"
            and not Path("/usr/lib/libwebkit2gtk-4.1.so.0").exists()
            and webkit.is_dir()
        ):
            return [
                "bwrap",
                "--bind",
                "/",
                "/",
                "--dev-bind",
                "/dev",
                "/dev",
                "--overlay-src",
                "/usr/lib",
                "--overlay-src",
                webkit,
                "--ro-overlay",
                "/usr/lib",
                "--",
                *command,
            ]
        return command

    def preflight(self) -> None:
        """确认本机解释器、uv、工具组、宿主接口与 WebView 均可用。"""
        self.bind()
        if self.selection["base"]:
            env = runtime._environment(self.state)
            tools = self.selection["base"]["identity"]
            versions = subprocess.check_output(
                [
                    runtime.PYTHON,
                    "-I",
                    "-B",
                    "-c",
                    "import platform,importlib.metadata as m;"
                    "from ghrah_toolchain import local_update;"
                    "print(platform.python_version(),m.version('ghrah-toolchain'),"
                    "m.version('mei'))",
                ],
                env=env,
                timeout=20,
                text=True,
            )
            if versions.split() != [
                CONTRACT["python"],
                tools["ghrah_toolchain"]["version"],
                tools["mei"]["version"],
            ]:
                raise ValueError("候选工具链或解释器版本不符")
            uv = self.base / "bin" / ("uv.exe" if os.name == "nt" else "uv")
            subprocess.run(
                [uv, "pip", "check", "--offline", "--no-config", "--python", runtime.PYTHON],
                check=True,
                timeout=30,
                env=env,
                stdout=subprocess.DEVNULL,
            )
        if self.selection["host"]:
            result = subprocess.check_output(self._host_command("--host-info"), timeout=15)
            version = self.selection["host"]["identity"]["version"]
            if json.loads(result) != dict(CONTRACT, version=version, managed=True):
                raise ValueError("原生宿主不支持目标桌面或文件能力")
            subprocess.run(self._host_command("--verify-webview"), check=True, timeout=35)

    def check_wheels(self, plan: Path, pin: str) -> None:
        """若媒介附带运行依赖文件，在停机前确认离线池能满足该版本的锁。"""
        requirements = plan.with_name("runtime-requirements.txt")
        if not requirements.exists():
            return
        if requirements.is_symlink() or sha(requirements) != pin:
            raise ValueError("运行依赖文件与候选回执不一致")
        uv = self.base / "bin" / ("uv.exe" if os.name == "nt" else "uv")
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--no-config",
                "--offline",
                "--no-index",
                "--no-deps",
                "--no-build",
                "--dry-run",
                "--target",
                self.state / "check",
                "--python",
                self.base / PYTHON,
                "-r",
                requirements,
            ],
            env=runtime._environment(self.state),
            check=True,
            timeout=60,
            stdout=subprocess.DEVNULL,
        )

    def desktop(self, generation: str, *, probe: bool) -> None:
        """确认指定代实时就绪。验收模式额外等待隐藏原生窗口加载同一实例的桌面页。"""
        self.bind()
        if runtime._generation(self.status()) != generation:
            raise ValueError("活动代已改变，拒绝启动")
        live = runtime.connect(self.state)
        if runtime._generation(live) != generation:
            raise ValueError("启动期间活动代发生变化")
        env = os.environ.copy()
        if os.name != "nt":
            env["GHRAH_PRIOR_SOCKETS"] = runtime._sockets(self.state)
        if self.selection["host"]:
            args = ["--managed", str(self.base)]
            if probe:
                args.append("--verify-desktop")
            command = self._host_command(*args)
        elif probe:
            return  # 故障恢复时原宿主没有跨平台的页面验收接口。
        else:
            command = [self.host if os.name == "nt" else self.app / "ghrah-desktop"]
        if probe:
            subprocess.run(command, env=env, check=True, timeout=175)
        else:
            subprocess.Popen(command, env=env, cwd=self.host.parent)


def require_closed() -> None:
    """不向用户窗口发出退出信号。无法核实同名进程时也请用户稍后重试。"""
    import psutil

    for process in psutil.process_iter(["name"]):
        name = (process.info["name"] or "").lower()
        if name in {BINARY, HOST[:15]}:
            raise ValueError("请保存文档并关闭桌面窗口，再继续操作")


def stopped(session: Session, allowed: set[str]) -> None:
    """仅允许停止本次选择涉及的代，并要求工具链明确确认停机。"""
    status = session.status()
    data = status["data"]
    if runtime._generation(status) not in allowed:
        raise ValueError("当前代不属于本次操作")
    if data["state"] == "running" and data["generation"] in allowed:
        require_closed()
        runtime.stop(session.state)
    elif data["state"] != "stopped":
        raise ValueError("未确认实例正常停机，请保留现场并重试")
