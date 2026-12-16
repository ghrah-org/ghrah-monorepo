# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Windows 受管启动：阻塞的 Win32 步骤必须离开内核事件循环。"""

import asyncio
import sys
import threading
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 受管启动路径")


class _FakePipe:
    max_bytes = 16 * 1024 * 1024

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.written = bytearray()
        self.accepted = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def accept(self, *, timeout: int | None = None) -> None:
        self.accepted = True

    def client_pid(self) -> int:
        return self.pid

    def write(self, data: bytes, *, timeout: int | None = None) -> None:
        self.written.extend(data)

    def shutdown(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    pid = 4321
    returncode = None

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def close(self) -> None:
        pass

    def kill(self) -> None:
        pass


async def _launch(monkeypatch):
    pipes = {}

    def fake_open(command, env, bootstrap_name, provider_name, caller_name):
        pipes["thread"] = threading.get_ident()
        pipes["command"] = command
        pipes["bootstrap_name"] = bootstrap_name
        pipes["provider_name"] = provider_name
        pipes["caller_name"] = caller_name
        return _FakeProcess(), _FakePipe(4321), _FakePipe(4321), _FakePipe(4321)

    from ghrah_kernel import windows_worker

    monkeypatch.setattr(windows_worker, "_open_suspended", fake_open)
    record = SimpleNamespace(
        command=["python.exe", "-c", "pass"],
        module=None,
        executable=sys.executable,
        environment={},
        configuration="{}",
    )
    process, endpoint, caller = await windows_worker.launch_worker(record, "cred", "enroll")
    await endpoint.aclose()
    return process, endpoint, caller, pipes


def test_launch_worker_runs_blocking_handshake_in_thread(monkeypatch):
    process, _endpoint, _caller, pipes = asyncio.run(_launch(monkeypatch))
    assert process.pid == 4321
    assert pipes["thread"] != threading.get_ident()
    assert pipes["command"][-1] == "--windows-bootstrap"
    # 三条专用管道地址都由 launch_worker 现场分配，并交给线程里的同步步骤。
    assert pipes["bootstrap_name"] != pipes["provider_name"] != pipes["caller_name"]
    assert len({pipes["bootstrap_name"], pipes["provider_name"], pipes["caller_name"]}) == 3


def test_launch_worker_keeps_rejecting_oversized_bootstrap(monkeypatch):
    from ghrah_kernel import windows_worker

    record = SimpleNamespace(
        command=["python.exe"],
        module=None,
        executable=sys.executable,
        environment={},
        configuration='{"blob": "' + "x" * windows_worker.BOOTSTRAP_LIMIT + '"}',
    )
    with pytest.raises(ValueError, match="超过大小限制"):
        asyncio.run(windows_worker.launch_worker(record, "cred", "enroll"))
