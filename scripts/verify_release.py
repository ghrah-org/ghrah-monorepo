# SPDX-License-Identifier: Apache-2.0
"""安装并验收已解包的发行版，保留证据后回收单次运行目录。"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path


class VerificationInterruptedError(Exception):
    """验收收到中断，退出前仍需收尾。"""


class ReleaseCheck:
    """管理单次验收的实例、子进程与独立证据目录。"""

    def __init__(self, args: argparse.Namespace, root: Path) -> None:
        self.args = args
        self.instance = root / "home" / "release-check"
        self.ghrah = [str(args.ghrah), "distro"]
        self.runtime: subprocess.Popen[bytes] | None = None
        self.interrupted: int | None = None
        self.user_home = root / "user"
        self.user_home.mkdir()
        self.env = {**os.environ, "GHRAH_EVIDENCE_DIR": str(args.evidence)}
        for key, directory in {
            "GHRAH_HOME": "home",
            "TMPDIR": "tmp",
            "XDG_CONFIG_HOME": "config",
            "XDG_DATA_HOME": "data",
            "XDG_CACHE_HOME": "cache",
            "NODE_COMPILE_CACHE": "node-cache",
            "PYTEST_DEBUG_TEMPROOT": "pytest",
        }.items():
            path = root / directory
            path.mkdir()
            self.env[key] = str(path)
        self.env.update(TMP=self.env["TMPDIR"], TEMP=self.env["TMPDIR"])

    def interrupt(self, signum: int, _frame: object) -> None:
        """记录首次信号，让主循环有机会完成停机和日志收集。"""
        if self.interrupted is None:
            self.interrupted = signum

    def check_signal(self) -> None:
        """在继续执行验收步骤前检查中断。"""
        if self.interrupted is not None:
            raise VerificationInterruptedError(signal.Signals(self.interrupted).name)

    def command(
        self,
        name: str,
        argv: list[str],
        timeout: float,
        *,
        cleanup: bool = False,
        capture: bool = False,
        environment: dict[str, str] | None = None,
    ) -> bytes:
        """限制命令执行时间，将输出写到运行目录之外。"""
        if not cleanup:
            self.check_signal()
        deadline = time.monotonic() + timeout
        with (self.args.evidence / f"{name}.log").open("a+b") as log:
            destination = (
                (self.args.evidence / f"{name}.jsonl").open("a+b") if capture else nullcontext(log)
            )
            with destination as output:
                offset = output.tell()
                process = subprocess.Popen(
                    argv,
                    env=environment or self.env,
                    start_new_session=True,
                    stdout=output,
                    stderr=log,
                )
                try:
                    while True:
                        if not cleanup:
                            self.check_signal()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(f"{name} 超时")
                        try:
                            process.wait(timeout=min(remaining, 0.2))
                        except subprocess.TimeoutExpired:
                            continue
                        break
                except VerificationInterruptedError, TimeoutError:
                    signal_group(process, signal.SIGTERM)
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                    signal_group(process, signal.SIGKILL)
                    process.wait()
                    raise
                if name == "probe":
                    signal_group(process, signal.SIGKILL)
                if process.returncode:
                    raise RuntimeError(f"{name} 退出码为 {process.returncode}")
                if capture:
                    output.seek(offset)
                    return output.read()
        return b""

    def status(self, *, cleanup: bool = False) -> dict:
        """读取正式 CLI 的实例状态信封。"""
        output = self.command(
            "status",
            [*self.ghrah, "status", self.instance.name, "--json"],
            5,
            cleanup=cleanup,
            capture=True,
        )
        data = json.loads(output)["data"]
        if not isinstance(data, dict):
            raise ValueError("status 没有返回实例状态")
        return data

    def wait_ready(self, runtime: subprocess.Popen[bytes], timeout: float) -> dict:
        """等待 Manager 实时状态可读，及时返回启动错误。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.check_signal()
            if runtime.poll() is not None:
                raise RuntimeError(f"实例在就绪前退出，退出码为 {runtime.returncode}")
            state = self.status()
            init = state.get("init", {})
            if state["state"] == "running" and init.get("live"):
                return state
            time.sleep(0.15)
        raise TimeoutError("等待实例就绪超时")

    def run(self, plan: dict) -> None:
        """从发布目录安装，获取真正监听地址后执行验收命令。"""
        self.command(
            "install",
            [
                *self.ghrah,
                "install",
                self.instance.name,
                "--release",
                str(self.args.release),
                "--json",
            ],
            self.args.install_timeout,
        )
        self.check_signal()
        runtime_env = {**self.env, "HOME": str(self.user_home)}
        if self.args.prepare:
            python = self.instance / "current" / "env" / ".venv" / "bin" / "python"
            self.command(
                "prepare", [str(python), "-I", str(self.args.prepare)], 30, environment=runtime_env
            )
        with (self.args.evidence / "instance.log").open("wb") as log:
            self.runtime = subprocess.Popen(
                [*self.ghrah, "start", self.instance.name, "--foreground"],
                env={**runtime_env, "PYTHONUNBUFFERED": "1"},
                start_new_session=True,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        budget_ms = plan["system"].get("startup_timeout_ms", 30_000)
        state = self.wait_ready(self.runtime, budget_ms / 1000 + 15)
        write_json(self.args.evidence / "ready.json", state)
        services = state["init"]["services"]
        ready = {key for key, service in services.items() if service["phase"] == "ready"}
        if ready != set(plan["boot"]):
            raise RuntimeError(f"就绪服务不符合开机集合: {sorted(ready)}")
        if self.args.probe:
            observer_url = state["addresses"].get("observer")
            if not observer_url:
                raise RuntimeError("实例未报告 Observer 地址")
            self.command(
                "probe",
                self.args.probe,
                self.args.probe_timeout,
                environment={**runtime_env, "GHRAH_OBSERVER_URL": observer_url},
            )
        self.check_signal()
        if self.runtime.poll() is not None:
            raise RuntimeError(f"实例在验收过程中退出，退出码为 {self.runtime.returncode}")

    def stop(self) -> None:
        """通过正式入口停止实例，确认前台监督者退出并保存最终状态。"""
        if self.runtime is None:
            return
        if self.runtime.poll() is None:
            # 即使中断发生在 start 写入实例记录前，也要等到能由 CLI 正常停机。
            deadline = time.monotonic() + 5
            while self.runtime.poll() is None and self.status(cleanup=True).get("pid") is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("未取得前台实例记录，无法确认停机")
                time.sleep(0.1)
        self.command("stop", [*self.ghrah, "stop", self.instance.name], 20, cleanup=True)
        self.runtime.wait(timeout=5)
        state = self.status(cleanup=True)
        write_json(self.args.evidence / "final-status.json", state)
        if self.runtime.returncode == 0 and state["state"] != "stopped":
            raise RuntimeError(f"实例未确认停止: {state['state']}")


def signal_group(process: subprocess.Popen[bytes], signum: int) -> None:
    """仅向脚本创建的命令进程组发送信号。"""
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        pass


def write_json(path: Path, value: dict) -> None:
    """写出可独立上传的验收回执。"""
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def execute(args: argparse.Namespace, plan: dict) -> int:
    """无论验收如何结束，都先收集日志，再处理本次创建的目录。"""
    root = Path(tempfile.mkdtemp(prefix="ghrah-release-", dir=args.temp_parent))
    try:
        check = ReleaseCheck(args, root)
    except OSError:
        shutil.rmtree(root)
        raise
    handlers = {
        signum: signal.signal(signum, check.interrupt) for signum in (signal.SIGINT, signal.SIGTERM)
    }
    error = None
    cleanup_error = None
    try:
        check.run(plan)
    except (VerificationInterruptedError, OSError, ValueError, RuntimeError, KeyError) as exc:
        error = str(exc)
    finally:
        try:
            check.stop()
            if check.runtime is not None and check.runtime.returncode and error is None:
                error = f"前台实例退出码为 {check.runtime.returncode}"
            shutil.rmtree(root)
        except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
            cleanup_error = str(exc)
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
    exit_code = 128 + check.interrupted if check.interrupted else int(bool(error or cleanup_error))
    write_json(
        args.evidence / "cleanup.json",
        {
            "exit_code": exit_code,
            "signal": signal.Signals(check.interrupted).name if check.interrupted else None,
            "error": error,
            "cleanup_error": cleanup_error,
            "temp_root": str(root),
            "temp_removed": not root.exists(),
        },
    )
    if cleanup_error:
        print(f"验收收尾失败: {cleanup_error}，临时目录 {root}")
    if error:
        print(f"验收失败: {error}")
    return exit_code


def main() -> int:
    """解析 Linux 发布验收参数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ghrah", type=Path, required=True, help="已验收 wheel 的 ghrah 入口")
    parser.add_argument("--release", type=Path, required=True, help="已校验并解包的发行版目录")
    parser.add_argument("--evidence", type=Path, required=True, help="新建的持久证据目录")
    parser.add_argument(
        "--temp-parent", type=Path, default=Path("/tmp"), help="已存在的短路径临时目录父级"
    )
    parser.add_argument("--install-timeout", type=int, default=600)
    parser.add_argument("--probe-timeout", type=int, default=300)
    parser.add_argument(
        "--prepare", type=lambda path: Path(path).resolve(), help="安装后用代内 Python 执行夹具"
    )
    parser.add_argument("probe", nargs=argparse.REMAINDER, help="在 -- 后提供业务验收命令")
    args = parser.parse_args()
    args.probe = args.probe[1:] if args.probe[:1] == ["--"] else args.probe
    args.ghrah = args.ghrah.absolute()
    args.release = args.release.resolve()
    args.evidence = args.evidence.resolve()
    if not os.access(args.ghrah, os.X_OK):
        parser.error(f"ghrah 入口不可执行: {args.ghrah}")
    if min(args.install_timeout, args.probe_timeout) <= 0:
        parser.error("超时必须大于零")
    with (args.release / "runtime-plan.json").open(encoding="utf-8") as stream:
        plan = json.load(stream)
    args.evidence.mkdir(parents=True)
    return execute(args, plan)


if __name__ == "__main__":
    raise SystemExit(main())
