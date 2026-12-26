# SPDX-License-Identifier: Apache-2.0
"""核对旧运行计划的内核身份、参数和两种管理连接，不启动外部候选程序。"""

import json
import os
import platform
import sys
from contextlib import ExitStack, nullcontext
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fixture_manifest import SOURCE_KERNEL
from ghrah_service_manager import kernel_host, runtime_plan
from ghrah_service_manager.agent_control import configure
from ghrah_service_manager.kernel_entry import PythonKernelEntry
from ghrah_service_manager.manifest import Distribution, ProjectAgentPolicy


def _empty_plan(schema):
    base = "components" if schema == 2 else "packages"
    wheels = {
        name: f"{base}/{name}/lib/{name.replace('-', '_')}-1.2.3-py3-none-any.whl"
        for name in ("ghrah-kernel", "ghrah-service-manager")
    }
    return {
        "kind": "runtime-plan",
        "schema": schema,
        "id": "kernel-only",
        "version": "0.3.0-test",
        "target": f"{platform.system().lower()}-{platform.machine().lower()}",
        "source_commit": "test",
        "system": {
            "python": platform.python_version(),
            "kernel": wheels["ghrah-kernel"],
            "manager": wheels["ghrah-service-manager"],
        },
        "wheels": wheels,
        base: {},
        **({"assembly": {}} if schema == 3 else {}),
        "services": {},
        "templates": {},
        "access": [],
        "boot": [],
    }


@pytest.mark.parametrize("schema", [2, 3])
def test_only_verified_wheel_becomes_kernel_entry(schema, tmp_path, monkeypatch):
    plan = _empty_plan(schema)
    file = tmp_path / "runtime-plan.json"
    file.write_text(json.dumps(plan))
    wheel = plan["system"]["kernel"]
    path = tmp_path / wheel
    # 只替换发布目录边界。读取器必须使用本代给出的路径和版本，并核验模块。
    factory = Mock()
    files = factory.return_value if schema == 2 else factory.from_packages.return_value
    files.path.return_value = path
    files.artifacts = {path: {"version": "1.2.3"}}
    monkeypatch.setattr(runtime_plan, "ReleaseFiles", factory)
    distribution = runtime_plan.load_runtime_plan(
        file, environment={"GHRAH_KERNEL": "other", "PATH": str(tmp_path)}
    )
    files.verify_wheels.assert_called_once_with(plan["wheels"])
    files.path.assert_called_once_with(wheel, artifact=True)
    files.module.assert_any_call(wheel, "ghrah_kernel")
    entry = distribution.kernel
    assert (entry.path, entry.version) == (path, "1.2.3")
    assert (entry.kind, entry.package, entry.module) == (
        "python-module",
        "ghrah-kernel",
        "ghrah_kernel",
    )
    assert entry.interpreter == sys.executable
    assert distribution.version == plan["version"] != entry.version
    assert not distribution.services and distribution.names is None
    assert "kernel" not in distribution.host
    with pytest.raises(FrozenInstanceError):
        entry.module = "other"
    files.module.side_effect = lambda _, name: _deny_kernel(name)
    with pytest.raises(ValueError, match="模块不属于本代"):
        runtime_plan.load_runtime_plan(file)


def _deny_kernel(name):
    if name == "ghrah_kernel":
        raise ValueError("模块不属于本代")


@pytest.mark.parametrize("schema", [2, 3])
@pytest.mark.parametrize("fault", ["absent", "executable", "extra"])
def test_legacy_plan_cannot_select_native_entry(tmp_path, schema, fault):
    plan = _empty_plan(schema)
    system = plan["system"]
    if fault == "absent":
        del system["kernel"]
    elif fault == "executable":
        system["kernel"] = "packages/ghrah-kernel-rs/bin/kernel"
    else:
        system["kernel_entry"] = {"type": "executable", "path": sys.executable}
    path = tmp_path / "runtime-plan.json"
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="配置字段|引导 wheel 未锁定"):
        runtime_plan.load_runtime_plan(path)


@pytest.mark.parametrize("schema", [5, True, 3.0])
def test_unknown_plan_never_defaults_to_python(tmp_path, schema):
    plan = _empty_plan(schema)
    del plan["system"]["kernel"]
    path = tmp_path / "runtime-plan.json"
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="Schema 2、3 或 4"):
        runtime_plan.load_runtime_plan(path)


def test_project_agent_reconfiguration_preserves_kernel(tmp_path):
    settings = {"service_id": "app", "kernel": {"module": "other"}}
    launch = {"key": "app", "configuration": json.dumps(settings)}
    distribution = Distribution(
        "example",
        (),
        {},
        {"launches": [launch]},
        ProjectAgentPolicy("app", "worker", tmp_path),
        kernel=SOURCE_KERNEL,
    )
    changed, token = configure(distribution, tmp_path / "agent.sock")
    assert changed.kernel is distribution.kernel
    assert (
        json.loads(changed.host["launches"][0]["configuration"])["agent_control"]["token"] == token
    )
    assert json.loads(launch["configuration"]) == settings


def _expected(root):
    return [
        "-m",
        "ghrah_kernel",
        "_kernel",
        "--config",
        str(root / "host.json"),
        "--report",
        str(root / "kernel.json"),
        "--distribution-version=release",
    ]


def test_invalid_entry_has_no_python_fallback(tmp_path):
    with pytest.raises(ValueError, match="绝对路径"):
        PythonKernelEntry(Path("kernel.whl"), "1")
    for invalid in (None, sys.executable, {"kind": "executable", "path": sys.executable}):
        with pytest.raises(ValueError, match="不支持"):
            kernel_host._kernel_arguments(invalid, tmp_path / "config", tmp_path / "report", "v")


@pytest.mark.skipif(os.name == "nt", reason="Unix 控制描述符")
async def test_unix_passes_only_the_kernel_control_fd(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("GHRAH_SUBJECT_DB_PATH", "private")
    monkeypatch.setenv("GHRAH_KERNEL", "other")
    child = object()

    async def spawn(*args, **options):
        (fd,) = options["pass_fds"]
        os.fstat(fd)
        assert list(args) == [
            sys.executable,
            *_expected(tmp_path),
            "--control-fd",
            str(fd),
            "--control-token",
            "test-only",
        ]
        assert options["start_new_session"] is True
        assert "GHRAH_SUBJECT_DB_PATH" not in options["env"]
        assert options["env"]["PATH"] == str(tmp_path)
        return child

    monkeypatch.setattr(kernel_host.asyncio, "create_subprocess_exec", spawn)
    with ExitStack() as resources:
        process, rpc = await kernel_host.launch_kernel(
            resources,
            tmp_path,
            tmp_path / "host.json",
            "release",
            "test-only",
            kernel=SOURCE_KERNEL,
        )
        assert process is child
        await rpc.aclose()


async def test_windows_passes_only_trusted_handle_and_sends_token_on_pipe(tmp_path, monkeypatch):
    server = Mock()
    handle = 814
    wire = Mock()
    pipe = SimpleNamespace(
        pipe_address=lambda: "test-address",
        pipe_listener=lambda address: nullcontext(server),
        connect_pipe=lambda address: nullcontext(SimpleNamespace(handle=handle)),
        PipeMessages=Mock(return_value=wire),
    )
    python = Mock(return_value=["base-python"])
    child = object()
    spawn = Mock(return_value=nullcontext(child))
    monkeypatch.setitem(sys.modules, "ghrah_kernel.windows_pipe", pipe)
    monkeypatch.setitem(
        sys.modules,
        "ghrah_kernel.windows_process",
        SimpleNamespace(WindowsProcess=spawn, python_command=python),
    )
    monkeypatch.setattr(kernel_host, "os", SimpleNamespace(name="nt", environ={"SAFE": "one"}))
    with ExitStack() as resources:
        process, rpc = await kernel_host.launch_kernel(
            resources,
            tmp_path,
            tmp_path / "host.json",
            "release",
            "test-only",
            kernel=SOURCE_KERNEL,
        )
        assert process is child
        server.accept.assert_called_once_with()
        python.assert_called_once_with(
            ["-I", *_expected(tmp_path), "--control-handle", str(handle)], {"SAFE": "one"}
        )
        spawn.assert_called_once_with(["base-python"], {"SAFE": "one"}, handle)
        pipe.PipeMessages.assert_called_once_with(server)
        wire.send.assert_called_once_with(b"test-only")
        await rpc.aclose()


async def test_native_preflight_has_no_implicit_python_launch(tmp_path, monkeypatch):
    from ghrah_service_manager.kernel_entry import NativeKernelEntry

    entry = NativeKernelEntry(tmp_path / "host", "1", "f" * 64, "kernel-only")
    with pytest.raises(FrozenInstanceError):
        entry.path = Path(sys.executable)
    spawn = Mock(side_effect=AssertionError("不能创建进程"))
    monkeypatch.setattr(kernel_host.asyncio, "create_subprocess_exec", spawn)
    with ExitStack() as stack, pytest.raises(ValueError, match="已验收绝对路径|不支持的内核"):
        await kernel_host.launch_kernel(
            stack, tmp_path, tmp_path / "host.json", "v", "test-only", kernel=entry
        )
    spawn.assert_not_called()


def test_native_plan_requires_complete_package_evidence(tmp_path):
    plan = _empty_plan(3)
    plan["schema"] = 4
    plan["system"]["kernel"] = "packages/ghrah-kernel-rs/bin/ghrah-kernel-rs"
    path = tmp_path / "runtime-plan.json"
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="摘要"):
        runtime_plan.load_runtime_plan(path)
