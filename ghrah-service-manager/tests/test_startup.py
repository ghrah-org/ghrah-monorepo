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
from fixture_manifest import SOURCE_KERNEL
from ghrah_service_manager.agent_intents import open_agent_intents, resolve_data_dir

WORKSPACE = Path(__file__).resolve().parents[2]


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text('schema = 1\nversion = "0.3.0-test"\nservices = []\n', encoding="utf-8")
    return path


@pytest.fixture
def service_manifest(tmp_path):
    names = tmp_path / "names.toml"
    names.write_text(
        (WORKSPACE / "ghrah-kernel/component.toml")
        .read_text()
        .replace("providers.names", "providers.registry"),
        encoding="utf-8",
    )
    observer = tmp_path / "observer.toml"
    observer.write_text(
        (WORKSPACE / "ghrah-observer-backend/component.toml")
        .read_text()
        .replace('requires_ready = ["names"]', 'requires_ready = ["registry"]'),
        encoding="utf-8",
    )
    shell = tmp_path / "web"
    shell.mkdir()
    for asset in ("index.html", "app.js", "style.css", "vue.js"):
        (shell / asset).touch()
    path = tmp_path / "services.toml"
    path.write_text(
        f"""
schema = 1
version = "0.3.0-test"
services = ["registry", "observer"]
components = ["names.toml", "observer.toml"]

[settings.observer]
web_root = {json.dumps(str(shell))}
asset_roots = {{}}
""",
        encoding="utf-8",
    )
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
async def start_init(manifest, *, inject=None, control=None):
    """启动真实 Init 子进程，测试失败时清理它的控制连接。"""
    command = (
        (sys.executable, str(Path(__file__).with_name("fixture_runtime.py")))
        if inject is None
        else (
            sys.executable,
            "-c",
            f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r})\n{inject}",
        )
    )
    process = await asyncio.create_subprocess_exec(
        *command,
        "--fixture",
        str(manifest),
        *(("--control-socket", str(control)) if control is not None else ()),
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


async def read_event(process):
    line = await asyncio.wait_for(process.stdout.readline(), 10)
    assert line, (await asyncio.wait_for(process.stderr.read(), 5)).decode()
    return json.loads(line)


async def read_ready(process):
    event = await read_event(process)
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
from fixture_runtime import main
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
from fixture_runtime import main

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
import fixture_runtime as entry
from ghrah_kernel.kernel_client import KernelClient

run = entry.run_empty_system
hello = KernelClient.hello

async def stop_during_hello(version, stop, kernel):
    async def interrupted(self, credential, **options):
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), 2)
        return await hello(self, credential, **options)

    KernelClient.hello = interrupted
    return await run(version, stop, kernel)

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


@pytest.mark.parametrize(
    ("filename", "old", "new"),
    [
        (
            "services.toml",
            'components = ["names.toml", "observer.toml"]',
            'components = ["observer.toml"]',
        ),
        ("services.toml", 'services = ["registry", "observer"]', 'services = ["observer"]'),
        ("names.toml", 'kind = "namespace"', 'kind = "namespace"\nrequires_ready = ["observer"]'),
        ("names.toml", 'provider = "namespace"', 'provider = "other"'),
        ("names.toml", 'kind = "namespace"', 'kind = "other"'),
        (
            "names.toml",
            'module = "ghrah_kernel.integration.entry"',
            'module = "ghrah_observer_backend"',
        ),
        ("names.toml", "schemes.ns]", "schemes.other]"),
        ("names.toml", '"bind", "unbind", "inspect"', '"bind", "unbind"'),
        ("observer.toml", 'kind = "observer"', 'kind = "namespace"'),
    ],
)
async def test_reject_invalid_names_before_launch(service_manifest, filename, old, new):
    source = service_manifest.with_name(filename)
    contents = source.read_text()
    assert old in contents
    source.write_text(contents.replace(old, new), encoding="utf-8")
    async with start_init(service_manifest) as process:
        [failed] = await read_result(process, 1)
        assert failed["event"] == "failed" and failed["phase"] == "manifest"
        assert "system.names" in failed["error"]
        assert "kernel_pid" not in failed


async def _service_command(command, path, action, *service, exit_code=0):
    process = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).with_name(command)),
        "--socket",
        str(path),
        action,
        *service,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), 5)
    assert process.returncode == exit_code, (stdout, stderr)
    return json.loads(stdout)


@pytest.mark.parametrize("committed", (False, True))
async def test_service_v2_cancels_start_while_publication_receipt_is_unknown(
    service_manifest, tmp_path, committed
):
    service_manifest.write_text(
        service_manifest.read_text().replace(
            'services = ["registry", "observer"]', 'services = ["registry"]'
        )
    )
    progress = tmp_path / "published"
    resume = tmp_path / "resume"
    inject = f"""
import asyncio
from pathlib import Path
from ghrah_kernel.kernel_client import KernelClient
from fixture_runtime import main

original = KernelClient.call
async def call(self, handle, action, arguments):
    progress = Path({str(progress)!r})
    if (action == 'replace_bindings' and not progress.exists()
            and any(change['target'] for change in arguments['changes'])):
        if {committed!r}:
            await original(self, handle, action, arguments)
        progress.touch()
        while not Path({str(resume)!r}).exists():
            await asyncio.sleep(0.01)
        raise TimeoutError('injected lost receipt')
    return await original(self, handle, action, arguments)
KernelClient.call = call
raise SystemExit(main())
"""
    control = tmp_path / "init.sock"

    async def service(action, *ids, exit_code=0):
        return await _service_command(
            "ghrah-servicectl", control, action, *ids, exit_code=exit_code
        )

    async with start_init(service_manifest, inject=inject, control=control) as process:
        assert (await read_event(process))["event"] == "ready"
        observer = (await service("status"))["result"]["observer"]
        assert observer["phase"] == "stopped" and not observer["enabled"]
        start = asyncio.create_task(service("start", "observer", exit_code=1))
        async with asyncio.timeout(5):
            while not progress.exists():
                await asyncio.sleep(0.01)
        pending = (await service("status"))["result"]["observer"]
        assert pending["phase"] == "starting" and pending["publication_pending"]
        stop = asyncio.create_task(service("stop", "observer"))
        async with asyncio.timeout(5):
            while (await service("status"))["result"]["observer"]["desired_state"] != "stopped":
                await asyncio.sleep(0.01)
        resume.touch()
        assert "启动已取消" in (await start)["error"]
        assert (await stop)["result"]["phase"] == "stopped"
        _assert_reaped([pending["pid"]])
        restarted = (await service("start", "observer"))["result"]
        assert restarted["phase"] == "ready" and restarted["instance_id"] != pending["instance_id"]
        assert (await service("start", "observer"))["result"]["changed"] is False
        assert "命名根" in (await service("stop", "registry", exit_code=1))["error"]
        process.terminate()
        assert (await read_result(process, 0))[-1]["event"] == "stopped"


def _assert_reaped(pids):
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


async def test_nonempty_startup_uses_versioned_service_commands(service_manifest, tmp_path):
    control = tmp_path / "init.sock"
    async with start_init(service_manifest, control=control) as process:
        ready = await read_event(process)
        assert ready["event"] == "ready" and ready["service_count"] == 2
        services = ready["services"]
        assert services["observer"]["details"]["observer_url"].startswith("http://127.0.0.1:")
        reader, writer = await asyncio.open_unix_connection(control)
        writer.write(b'{"action":"disable","service":"observer"}\n')
        await writer.drain()
        rejected = json.loads(await reader.readline())
        writer.close()
        await writer.wait_closed()
        assert rejected["ok"] is False and "协议版本 2" in rejected["error"]
        current = (await _service_command("ghrah-servicectl", control, "status"))["result"]
        assert current["observer"]["instance_id"] == services["observer"]["instance_id"]
        assert (await _service_command("ghrah-servicectl", control, "stop", "observer"))["result"][
            "phase"
        ] == "stopped"
        refused = await _service_command(
            "ghrah-servicectl", control, "stop", "registry", exit_code=1
        )
        assert refused == {"version": 2, "ok": False, "error": "运行期禁止单独停止命名根"}
        root = (await _service_command("ghrah-servicectl", control, "status"))["result"]["registry"]
        assert root["instance_id"] == services["registry"]["instance_id"]
        observer = (await _service_command("ghrah-servicectl", control, "start", "observer"))[
            "result"
        ]
        assert (
            observer["phase"] == "ready"
            and observer["instance_id"] != services["observer"]["instance_id"]
        )
        process.terminate()
        [stopped] = await read_result(process, 0)
        assert stopped["event"] == "stopped" and stopped["kernel_exit_code"] == 0
        assert stopped["services_stopped"] == ["observer", "registry"]
        assert not control.exists()
        _assert_reaped(
            [ready["kernel_pid"], root["pid"], observer["pid"], services["observer"]["pid"]]
        )


@pytest.mark.parametrize("trigger", ["names", "signal"])
async def test_interrupted_boot_reaps_partial_graph(
    service_manifest, tmp_path, monkeypatch, trigger
):
    observer = service_manifest.with_name("observer.toml")
    observer.write_text(observer.read_text().replace('requires_ready = ["registry"]', ""))
    state = tmp_path / "boot.json"
    monkeypatch.setenv("GHRAH_TEST_BOOT_STATE", str(state))
    inject = """
import asyncio
import json
import os
from pathlib import Path
from fixture_runtime import main
from ghrah_service_manager.services import ServiceManager

hook = ServiceManager._hook

async def pause(self, key, action, arguments):
    if key == "observer" and action == "ready":
        domains = await self.client.process_snapshot()
        path = Path(os.environ["GHRAH_TEST_BOOT_STATE"])
        written = path.with_suffix(".tmp")
        written.write_text(json.dumps({d["service_key"]: d["pid"] for d in domains["domains"]}))
        written.replace(path)
        await asyncio.Event().wait()
    return await hook(self, key, action, arguments)

ServiceManager._hook = pause
raise SystemExit(main())
"""
    control = tmp_path / "init.sock"
    async with start_init(service_manifest, inject=inject, control=control) as process:
        async with asyncio.timeout(10):
            while not state.exists():
                await asyncio.sleep(0.01)
        pids = json.loads(state.read_text())
        assert pids.keys() == {"registry", "observer"}
        if trigger == "names":
            os.kill(pids["registry"], signal.SIGKILL)
            [terminal] = await read_result(process, 1)
            assert terminal["event"] == "failed" and terminal["phase"] == "startup"
            assert "命名根意外退出：registry" in terminal["error"]
            assert f"退出码 {-signal.SIGKILL}" in terminal["error"]
        else:
            process.terminate()
            [terminal] = await read_result(process, 0)
            assert terminal["event"] == "stopped"
            assert terminal["services_stopped"] == ["observer", "registry"]
        assert terminal["kernel_exit_code"] == 0 and not control.exists()
        _assert_reaped([terminal["kernel_pid"], *pids.values()])


async def test_supervision_failure_reaps_nonempty_graph(service_manifest, tmp_path, monkeypatch):
    trigger = tmp_path / "fail-watch"
    monkeypatch.setenv("GHRAH_TEST_FAIL_WATCH", str(trigger))
    inject = """
import asyncio
import os
from pathlib import Path
from fixture_runtime import main
from ghrah_service_manager.services import ServiceManager

async def fail(self):
    trigger = Path(os.environ["GHRAH_TEST_FAIL_WATCH"])
    while not trigger.exists():
        await asyncio.sleep(0.01)
    raise LookupError("test supervision failure")

ServiceManager.watch = fail
raise SystemExit(main())
"""
    control = tmp_path / "init.sock"
    async with start_init(service_manifest, inject=inject, control=control) as process:
        ready = await read_event(process)
        assert ready["event"] == "ready" and control.exists()
        trigger.touch()
        [failed] = await read_result(process, 1)
        assert failed["event"] == "failed" and failed["phase"] == "running"
        assert "test supervision failure" in failed["error"] and failed["kernel_exit_code"] == 0
        assert not control.exists()
        _assert_reaped([ready["kernel_pid"], *(s["pid"] for s in ready["services"].values())])


async def test_startup_rechecks_agent_database_before_launch(tmp_path, capsys):
    from ghrah_service_manager.agent_intents import FILE, preflight_agent_intents
    from ghrah_service_manager.manifest import Distribution, ProjectAgentPolicy
    from ghrah_service_manager.runtime import run_system

    subject = {"key": "app", "configuration": json.dumps({"service_id": "app"})}
    plan = Distribution(
        "test",
        (),
        {},
        {"launches": [subject]},
        ProjectAgentPolicy("app", "template", tmp_path),
        kernel=SOURCE_KERNEL,
    )
    preflight_agent_intents(tmp_path)
    (tmp_path / FILE).write_bytes(b"invalid after check")
    assert await run_system(plan, asyncio.Event()) == 1
    event = json.loads(capsys.readouterr().out)
    assert event["event"] == "failed" and event["phase"] == "startup"
    assert event["kernel_pid"] is None and "运行意图库" in event["error"]
