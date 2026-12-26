# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""用服务管理器装配的控制连接、身份目录及命名服务启动两种内核。"""

import asyncio
import copy
import json
import secrets
import subprocess
from multiprocessing import Pipe
from pathlib import Path
from tempfile import TemporaryDirectory

from _kernel_process import KernelTarget, launch_test_kernel
from fixture_manifest import load_manifest

from ghrah_kernel.client import RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection

COMPONENT = Path(__file__).resolve().parents[1] / "component.toml"


def _invalid(host: dict):
    yield "unknown-field", {**host, "command": "unexpected"}
    yield "duplicate-launch", {**host, "launches": host["launches"] * 2}
    for name, patch in {
        "unknown-principal": {"binding": {"principal": "unknown"}},
        "reserved-argument": {"arguments": ["--credential=unexpected"]},
        "reserved-bootstrap": {"arguments": ["--windows-bootstrap"]},
        "duplicate-env": {"environment": [["LANG", "x"], ["LANG", "y"]]},
        "invalid-env": {"environment": [["X=Y", "x"]]},
        "invalid-module": {"module": "bad/name"},
        "oversize": {
            "configuration": json.dumps(
                {
                    "provider": "namespace",
                    "administrator": host["callers"]["control"]["principal"],
                    "value": "x" * 65536,
                }
            )
        },
    }.items():
        data = copy.deepcopy(host)
        data["launches"][0].update(patch)
        yield name, data


def _arguments(config: Path, report: Path, version: str, fd: int, token: str) -> list[str]:
    return [
        "--config",
        str(config),
        "--report",
        str(report),
        f"--distribution-version={version}",
        "--control-fd",
        str(fd),
        "--control-token",
        token,
    ]


def _reject(target: KernelTarget, data: dict, root: Path) -> None:
    try:
        host_configuration(data)
    except ValueError, TypeError:
        pass
    else:
        raise AssertionError("Python 装配器接受了非法输入")
    config, report = root / "invalid.json", root / "invalid-report.json"
    config.write_text(json.dumps(data))
    parent, child = Pipe()
    with parent, child:
        # 快速拒绝可能早于读取 /proc，另以退出状态和诊断验证，不算成功启动。
        result = subprocess.run(
            [
                *target.checked_command(),
                "_kernel",
                *_arguments(config, report, "test", child.fileno(), "test"),
            ],
            pass_fds=(child.fileno(),),
            timeout=5,
            capture_output=True,
        )
    assert result.returncode == 1 and result.stderr and not report.exists(), result.returncode
    assert b"panicked at" not in result.stderr


async def _boot(distribution, root: Path) -> dict:
    config, report = root / "host.json", root / "kernel.json"
    config.write_text(json.dumps(distribution.host))
    control, child = Pipe()
    token = secrets.token_hex(16)
    with control, child:
        process = await launch_test_kernel(
            *_arguments(config, report, distribution.version, child.fileno(), token),
            pass_fds=(child.fileno(),),
        )
        child.close()
        client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(control))))
        try:
            async with asyncio.timeout(10):
                hello = await client.hello(token, requires_ns_root=False, accept_exit_ack=True)
                assert hello["version"] == distribution.version
                assert hello["kernel_pid"] == process.pid and hello["proc_handle"]
                assert hello["ns_root_handle"] is None
                assert (await client.process_snapshot())["domains"] == []
                if distribution.names:
                    service = distribution.services[distribution.names]
                    launch = service.launch
                    domain = await client.spawn(
                        distribution.names, launch.kind, spawn_key="initial", entry_key=launch.key
                    )
                    result = await client.register(domain["domain_id"], service.schemes, "initial")
                    assert "ns" in result["scheme_handles"]
                await client.shutdown()
                assert await process.wait() == 0
        finally:
            await client.aclose()
            if process.returncode is None:
                try:
                    await asyncio.wait_for(process.wait(), 4)
                except TimeoutError:
                    process.kill()
                    await process.wait()
                    raise
    final = json.loads(report.read_bytes())
    assert not final["errors"] and final["stats"]["domains_live"] == 0
    assert all(domain["reaped"] for domain in final["domains"])
    return {"version": hello["version"], "names": distribution.names, "exit": process.returncode}


async def startup(target: KernelTarget) -> dict:
    """先跑两个合法样例，再逐项验证错误输入均在就绪前被拒绝。"""
    evidence = {}
    for names in (False, True):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "system.toml"
            manifest.write_text(
                'schema=1\nversion="0.3.0-test"\n'
                + (
                    f'services=["names"]\ncomponents=[{json.dumps(str(COMPONENT))}]\n'
                    if names
                    else "services=[]\n"
                )
            )
            distribution = load_manifest(manifest)
            evidence["names" if names else "empty"] = await _boot(distribution, root)
            if names:
                for name, data in _invalid(distribution.host):
                    _reject(target, data, root)
                    evidence[name] = "rejected"
    return evidence
