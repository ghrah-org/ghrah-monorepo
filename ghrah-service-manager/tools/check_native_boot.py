# SPDX-License-Identifier: Apache-2.0
"""仅在显式指定的可信 Linux 空图安装代上验证真实进程。不会更新实例指针。"""

import argparse
import hashlib
import json
import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

# 两种故障通过代内公开入口注入。正常启停始终直接执行安装代的管理器模块。
_FAULT = """
import asyncio, os, signal, socket, sys
from pathlib import Path
from ghrah_service_manager.runtime_plan import load_runtime_plan
from ghrah_service_manager.runtime import run_system

async def run():
    root = Path.cwd()
    dist = load_runtime_plan(Path(sys.argv[1]), data_root=root / "data", instance_root=root)
    if sys.argv[2] == "config":
        dist.host["identities"] = {}
    else:
        def sockets():
            return {p for p in Path("/proc/self/fd").iterdir() if p.is_socket()}
        existing = sockets()
        def close_control():
            control, = sockets() - existing
            with socket.fromfd(int(control.name), socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.shutdown(socket.SHUT_RDWR)
        asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, close_control)
    return await run_system(dist, asyncio.Event())

raise SystemExit(asyncio.run(run()))
"""


def _event(proc: subprocess.Popen, timeout: int) -> dict:
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if not selector.select(timeout):
            raise RuntimeError("管理器回执超时")
        return json.loads(proc.stdout.readline())


def _process(pid: int, parent: int, program: Path, version: str) -> tuple[dict, bytes]:
    root = Path("/proc") / str(pid)
    image = root / "exe"
    assert int((root / "stat").read_text().split()[3]) == parent
    assert image.resolve(strict=True) == program and program.samefile(image)
    argv = (root / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    assert len(argv) == 11 and argv[:3] == [os.fsencode(program), b"_kernel", b"--config"]
    config = Path(os.fsdecode(argv[3]))
    assert config.name == "host.json" and argv[4] == b"--report"
    assert argv[5] == os.fsencode(config.with_name("kernel.json"))
    assert argv[6:8] == [f"--distribution-version={version}".encode(), b"--control-fd"]
    assert argv[9] == b"--control-token" and len(argv[10]) == 32
    fd = int(argv[8])
    assert fd >= 3 and (root / "fd" / str(fd)).is_socket()
    host = json.loads(config.read_bytes())
    assert not host["launches"] and host["callers"]["control"]["resolution_scope"] is None
    return {
        "exe": str(program),
        "sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
        "control_fd": fd,
    }, argv[10]


def _run(generation: Path, work: Path, case: str) -> dict:
    work.mkdir()
    python = generation / "env/.venv/bin/python"
    base = generation
    plan = json.loads((base / "runtime-plan.json").read_bytes())
    assert plan["id"] == "kernel-only" and plan["schema"] == 4
    relative = "packages/ghrah-kernel-rs/bin/ghrah-kernel-rs"
    assert plan["system"]["kernel"] == relative and not plan["services"]
    if case == "missing":
        base = work / "broken"
        shutil.copytree(generation / "packages", base / "packages")
        for name in (
            "runtime-plan.json",
            "packages.toml",
            "runtime-requirements.txt",
            "distribution-lock.json",
            "distribution-inputs.json",
        ):
            shutil.copy2(generation / name, base / name)
        (base / relative).unlink()
    path = base / "runtime-plan.json"
    args = [
        "-m",
        "ghrah_service_manager",
        "--runtime-plan",
        path,
        "--data-root",
        work / "data",
        "--instance-root",
        work,
    ]
    if case in ("config", "eof"):
        args = ["-c", _FAULT, path, case]
    start = time.monotonic()
    # 不继承工程搜索路径、测试开关或个人配置。
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work)}
    proc = subprocess.Popen(
        [python, "-IB", *args],
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    try:
        first = _event(proc, 10)
        result = {"events": [first]}
        token = None
        if case in ("config", "missing"):
            assert first["event"] == "failed"
            assert first["phase"] == ("manifest" if case == "missing" else "handshake")
            assert first["expected_kernel"]["backend"] == "rust"
            if case == "missing":
                assert "kernel_pid" not in first
            else:
                assert first["kernel_pid"] > 0 and first["kernel_exit_code"] != 0
        else:
            assert first["event"] == "ready" and first["service_count"] == 0
            assert first["version"] == plan["version"]
            pid = first["kernel_pid"]
            with os.fdopen(os.pidfd_open(pid), "rb") as handle:
                actual, token = _process(pid, proc.pid, base / relative, plan["version"])
                result.update(actual)
                result["ready_ms"] = round((time.monotonic() - start) * 1000)
                assert first["kernel"]["backend"] == "rust"
                assert first["kernel"]["package"] == "ghrah-kernel-rs"
                assert first["kernel"]["sha256"] == actual["sha256"]
                hello = first["handshake"]
                assert hello["management"] and not hello["namespace_root"]
                assert hello["snapshot_pages"] and hello["exit_ack"] and hello["domain_count"] == 0
                if case == "early_exit":
                    signal.pidfd_send_signal(handle.fileno(), signal.SIGKILL)
                elif case == "eof":
                    proc.send_signal(signal.SIGUSR1)
                else:
                    proc.terminate()
                last = _event(proc, 12)
            result["events"].append(last)
            assert last["kernel_pid"] == pid and last["kernel"] == first["kernel"]
            if case == "normal":
                assert last["event"] == "stopped" and last["kernel_exit_code"] == 0
                assert last["clean"] and last["children_reaped"] and last["domains_live"] == 0
            else:
                assert last["event"] == "failed" and last["phase"] == "running"
                assert last["kernel_exit_code"] == (-signal.SIGKILL if case == "early_exit" else 0)
        remaining, errors = proc.communicate(timeout=5)
        assert not remaining and proc.returncode == (0 if case == "normal" else 1)
        if token and (token in errors or token in json.dumps(result).encode()):
            raise RuntimeError("诊断意外包含凭证")
        if pid := first.get("kernel_pid"):
            assert not Path("/proc", str(pid)).exists()
        assert not list(work.glob("ghrah-manager-*"))
        return result
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def main() -> None:
    """逐例使用临时实例目录，只输出脱敏的诊断与进程事实。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", required=True, type=Path)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "linux":
        parser.error("需要 Linux 且不能禁用断言")
    generation = args.generation.resolve(strict=True)
    with TemporaryDirectory() as tmp:
        results = {
            case: _run(generation, Path(tmp) / case, case)
            for case in ("normal", "config", "missing", "early_exit", "eof")
        }
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
