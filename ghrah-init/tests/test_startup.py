# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import os
import platform
import signal
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from ghrah_init.agent_intents import open_agent_intents, resolve_data_dir


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text('schema = 1\nversion = "0.3.0-test"\nservices = []\n', encoding="utf-8")
    return path


def test_init_intent_store_requires_exclusive_owner(tmp_path):
    with open_agent_intents(tmp_path), pytest.raises(ValueError, match="目录已有运行实例"):
        with open_agent_intents(tmp_path):
            pytest.fail("第二个 Init 不应取得同一个运行意图库")
    with open_agent_intents(tmp_path) as restarted:
        assert restarted.running() == []
    with pytest.raises(ValueError, match="切换 Init 数据目录前须显式迁移"):
        resolve_data_dir(str(tmp_path / "new"), tmp_path)


@asynccontextmanager
async def start_init(manifest, *, inject=None):
    """启动真实 Init 子进程，测试失败时清理它的控制连接。"""
    command = (
        (str(Path(sys.executable).with_name("ghrah-init")),)
        if inject is None
        else (sys.executable, "-c", inject)
    )
    process = await asyncio.create_subprocess_exec(
        *command,
        "--manifest",
        str(manifest),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.kill()
            await asyncio.wait_for(process.communicate(), 10)


async def read_ready(process):
    line = await asyncio.wait_for(process.stdout.readline(), 10)
    assert line, (await asyncio.wait_for(process.stderr.read(), 5)).decode()
    event = json.loads(line)
    assert event == {
        "event": "ready",
        "version": "0.3.0-test",
        "kernel_pid": event["kernel_pid"],
        "service_count": 0,
    }
    assert event["kernel_pid"] != process.pid
    return event["kernel_pid"]


async def read_result(process, exit_code):
    stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
    assert process.returncode == exit_code, (stdout, stderr)
    return [json.loads(line) for line in stdout.splitlines()]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize(
    "ipc_mode",
    [
        None,
        "threaded",
        pytest.param(
            "nonblocking",
            marks=pytest.mark.skipif(sys.platform != "linux", reason="验证 Linux 非阻塞端点"),
        ),
    ],
)
async def test_empty_system_stops_cleanly(manifest, signum, ipc_mode, monkeypatch):
    if ipc_mode is None:
        monkeypatch.delenv("GHRAH_KERNEL_IPC", raising=False)
    else:
        monkeypatch.setenv("GHRAH_KERNEL_IPC", ipc_mode)
    async with start_init(manifest) as process:
        kernel_pid = await read_ready(process)
        if sys.platform == "linux":
            threads = len(list(Path(f"/proc/{kernel_pid}/task").iterdir()))
            expected_nonblocking = ipc_mode == "nonblocking" or (
                ipc_mode is None and platform.machine() == "x86_64"
            )
            assert (threads == 1) == expected_nonblocking
        os.killpg(process.pid, signum)
        assert await read_result(process, 0) == [
            {
                "event": "stopped",
                "kernel_pid": kernel_pid,
                "kernel_exit_code": 0,
                "service_count": 0,
            }
        ]


async def test_nonempty_manifest_does_not_launch_kernel(manifest):
    manifest.write_text(
        'schema = 1\nversion = "0.3.0-test"\nservices = ["core"]\n', encoding="utf-8"
    )
    async with start_init(manifest) as process:
        [failure] = await read_result(process, 1)
        assert failure["event"] == "failed" and failure["phase"] == "manifest"


async def test_handshake_failure_reaps_kernel_without_reporting_ready(manifest):
    inject = """
from ghrah_init.__main__ import main
from ghrah_kernel.kernel_client import KernelClient

hello = KernelClient.hello

async def reject(self, credential, **options):
    return await hello(self, "invalid-test-credential", **options)

KernelClient.hello = reject
raise SystemExit(main())
"""
    async with start_init(manifest, inject=inject) as process:
        [failure] = await read_result(process, 1)
        assert failure["event"] == "failed" and failure["phase"] == "startup"
        assert failure["kernel_pid"] > 0 and failure["kernel_exit_code"] == 0


async def test_unresponsive_kernel_is_reaped_after_startup_timeout(manifest):
    inject = """
import asyncio
import sys
from ghrah_init.__main__ import main

spawn = asyncio.create_subprocess_exec

async def unresponsive(*args, **options):
    return await spawn(sys.executable, "-c", "import time; time.sleep(60)", **options)

asyncio.create_subprocess_exec = unresponsive
raise SystemExit(main())
"""
    async with start_init(manifest, inject=inject) as process:
        [failure] = await read_result(process, 1)
        assert failure["event"] == "failed" and failure["phase"] == "startup"
        assert failure["kernel_pid"] > 0 and failure["kernel_exit_code"] == -signal.SIGKILL


async def test_stop_during_handshake_reaps_kernel_without_reporting_ready(manifest):
    inject = """
import asyncio
import os
import signal
from ghrah_init import __main__ as entry
from ghrah_kernel.kernel_client import KernelClient

run = entry.run_empty_system
hello = KernelClient.hello

async def stop_during_hello(version, stop):
    async def interrupted(self, credential, **options):
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), 2)
        return await hello(self, credential, **options)

    KernelClient.hello = interrupted
    return await run(version, stop)

entry.run_empty_system = stop_during_hello
raise SystemExit(entry.main())
"""
    async with start_init(manifest, inject=inject) as process:
        [stopped] = await read_result(process, 0)
        assert stopped["event"] == "stopped" and stopped["kernel_exit_code"] == 0
        assert stopped["service_count"] == 0


async def test_kernel_death_ends_init_with_failure(manifest):
    async with start_init(manifest) as process:
        kernel_pid = await read_ready(process)
        os.kill(kernel_pid, signal.SIGKILL)
        [failure] = await read_result(process, 1)
        assert failure["event"] == "failed" and failure["phase"] == "running"
        assert failure["kernel_pid"] == kernel_pid
        assert failure["kernel_exit_code"] == -signal.SIGKILL


async def test_init_death_ends_kernel_on_control_eof(manifest):
    async with start_init(manifest) as process:
        kernel_pid = await read_ready(process)
        process.kill()
        assert await read_result(process, -signal.SIGKILL) == []
        probe = await asyncio.create_subprocess_exec(
            "ps", "-o", "stat=", "-p", str(kernel_pid), stdout=asyncio.subprocess.PIPE
        )
        status, _ = await asyncio.wait_for(probe.communicate(), 5)
        assert not status.strip() or status.strip().startswith(b"Z"), status
