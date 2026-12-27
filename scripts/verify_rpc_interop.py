# SPDX-License-Identifier: Apache-2.0
"""在独立的 wheel 环境中用受信宿主、真实管理器和三种 SDK 核验普通调用。"""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import sys
import tarfile
import tempfile
from importlib.metadata import version
from multiprocessing import Pipe
from pathlib import Path
from zipfile import ZipFile

import ghrah_kernel
import ghrah_service_manager
from ghrah_kernel.client import RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.contracts import NAMESPACE_SCHEMES
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection
from ghrah_service_manager import runtime
from ghrah_service_manager.kernel_entry import NativeKernelEntry, PythonKernelEntry
from ghrah_service_manager.manifest import _assemble_manifest
from ghrah_service_manager.services import ServiceManager

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "kernel_consumers"
sys.path.insert(0, str(HERE.parent / "ghrah-kernel/tests"))
from _kernel_artifact import verify  # noqa: E402
from _kernel_process import KernelTarget, digest, launch_test_kernel, select_target  # noqa: E402


def _sources(root, pattern):
    members = {
        p.relative_to(root).as_posix(): digest(p)
        for p in sorted(root.rglob(pattern))
        if p.is_file() and "__pycache__" not in p.parts
    }
    assert members
    return hashlib.sha256(json.dumps(members, sort_keys=True).encode()).hexdigest()


def _inputs(args):
    if digest(args.lock) != args.lock_sha256:
        raise ValueError("外部锁摘要不符")
    lock = json.loads(args.lock.read_bytes())
    for module in (ghrah_kernel, ghrah_service_manager):
        name = module.__name__
        base = Path(module.__file__).resolve().parent
        assert base.is_relative_to(Path(sys.prefix).resolve())
        wheel = args.dist / lock[name]["name"]
        assert digest(wheel) == lock[name]["sha256"]
        with ZipFile(wheel) as archive:
            members = {
                p for p in archive.namelist() if p.startswith(name + "/") and p.endswith(".py")
            }
            assert members == {p.relative_to(base.parent).as_posix() for p in base.rglob("*.py")}
            assert all(archive.read(p) == (base.parent / p).read_bytes() for p in members)
    assert digest(args.go) == lock["go"] and digest(Path(sys.executable)) == lock["python"]
    assert digest(Path(shutil.which("node"))) == lock["node"]
    assert _sources(args.node / "node_modules", "*") == lock["node_modules"]
    assert _sources(FIXTURES, "*") == lock["fixtures"]
    sdk = args.node / "node_modules/@ghrah/kernel-node"
    (archive,) = args.dist.glob("ghrah-kernel-node-*.tgz")
    assert digest(archive) == lock["node_pack"]
    with tarfile.open(archive) as package:
        for item in package:
            if item.isfile():
                name = Path(item.name).relative_to("package")
                assert (
                    ".." not in name.parts
                    and (sdk / name).read_bytes() == package.extractfile(item).read()
                )
    assert json.loads((sdk / "package.json").read_text())["name"] == "@ghrah/kernel-node"
    if args.backend == "rust":
        binary = args.candidate / "ghrah-kernel-rs"
        receipt = verify(binary, args.candidate / "receipt.json", lock["receipt"])
        entry = NativeKernelEntry(
            binary, receipt["version"], receipt["binary"]["sha256"], "sdk-interop"
        )
        return KernelTarget(binary, entry.sha256), entry
    return KernelTarget(None, lock["python"]), PythonKernelEntry(
        args.dist / lock["ghrah_kernel"]["name"], version("ghrah-kernel")
    )


def _graph(args, work, js, entry):
    ns = NAMESPACE_SCHEMES[0]
    providers = {
        "names": dict(
            provider="namespace",
            kind="namespace",
            launch=dict(module="ghrah_kernel.integration.entry"),
            schemes={"ns": dict(contract=ns["contract"], actions=ns["actions"])},
        )
    }
    for key, scheme, contract, actions, command in (
        ("go", "probe", "experiment.sdk-probe/v1", ["echo", "delay"], [str(args.go)]),
        (
            "node",
            "orders",
            "example.orders/v1",
            ["submit", "read", "callback"],
            [shutil.which("node"), str(js)],
        ),
        (
            "python",
            "audit",
            "example.audit/v1",
            ["audit"],
            [sys.executable, "-IB", str(FIXTURES / "order_client.py")],
        ),
    ):
        providers[key] = dict(
            provider=key,
            kind=key,
            requires_ready=["names"],
            launch=dict(module=None, executable=command[0], arguments=tuple(command[1:])),
            schemes={
                "lifecycle": dict(contract="ghrah.service-lifecycle/v1", actions=["ready"]),
                scheme: dict(contract=contract, actions=actions),
            },
            bindings={
                scheme: dict(path="/rpc/" + key, scheme=scheme, scope="system", namespace="system")
            },
        )
    raw = dict(
        version="0.3.0",
        services=list(providers),
        settings={k: dict(exchange=str(work)) for k in ("go", "node", "python")},
        access=[
            dict(subject=s, resource=r, actions=a)
            for s, r, a in (
                ("node", "go", ["echo"]),
                ("node", "python", ["audit"]),
                ("python", "node", ["submit", "read", "callback"]),
                ("go", "node", ["read"]),
            )
        ],
    )
    graph = _assemble_manifest(
        work / "consumer.json",
        raw,
        providers,
        {"python": args.mode, "names": args.mode},
        None,
        kernel=entry,
        names_service="names",
    )
    graph.host["callers"]["control"]["diagnostics"] = True
    return graph


async def _read(file):
    async with asyncio.timeout(10):
        while not file.exists():
            await asyncio.sleep(0.005)
    result = json.loads(file.read_bytes())
    if "failure" in result:
        raise RuntimeError(result["failure"])
    return result


async def _go(work, order):
    # Go 进程的文件接口只接受测试指令，实际动作经内核句柄发给 Node。
    seq = 0

    async def command(op, error=None, **params):
        nonlocal seq
        seq += 1
        tmp = work / "job.tmp"
        tmp.write_text(json.dumps(dict(op=op, **params)))
        tmp.rename(work / f"request-{seq:05d}.json")
        reply = await _read(work / f"result-{seq:05d}.json")
        if error:
            assert reply["error"]["code"] == error, reply
            return error
        assert "error" not in reply, reply
        return reply.get("result")

    denied = await command("open", "ACCESS_DENIED", path="/rpc/python", actions=["audit"])
    handle = (await command("open", path="/rpc/node", actions=["read"]))["handle_id"]
    try:
        await command(
            "invoke",
            "ACCESS_DENIED",
            reference=handle,
            action="callback",
            value={"begin": "independent"},
        )
        await command("invoke", "ACCESS_DENIED", reference=handle, action="submit", value={})
        for _ in range(12):
            ref = await command("invoke", reference=handle, action="read", value={})
            try:
                r = await command("wait", reference=ref, timeout_ms=2000)
                assert r["value"] == order["rows"] and r["call_error"] is None, r
                assert r["delivery_status"] == "DELIVERED" and r["settlement_state"] == "COMPLETED"
                assert r["effect_evidence"] == "PROVIDER_REPORTED_NO_EFFECT"
            finally:
                await command("close", reference=ref)
        return dict(subject=denied, action="ACCESS_DENIED", reads=12, last=r)
    finally:
        await command("close", reference=handle)


async def _exercise(manager, graph, work, pid, args):
    client = manager.client
    await manager.boot(graph.initial, agent_subject=None)
    images = {}
    for name, expected in (
        ("names", sys.executable),
        ("go", args.go),
        ("python", sys.executable),
        ("node", shutil.which("node")),
    ):
        state = await manager.start(name)
        child = state["pid"]
        proc = Path(f"/proc/{child}")
        assert int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1]) == pid
        image = proc / "exe"
        assert image.samefile(expected) and digest(image) == digest(Path(expected))
        images[name] = dict(pid=child, exe=str(image.resolve()), sha256=digest(image))
    before = await client.stats()
    (work / "start").touch()
    order = await _read(work / "order.json")

    def fds():
        return len(list(Path(f"/proc/{images['go']['pid']}/fd").iterdir()))

    start = fds()
    go = await _go(work, order)
    resources = ("handles", "objects", "invocations", "inflight", "sessions_active", "domains_live")
    async with asyncio.timeout(2):
        while True:
            after = await client.stats()
            if all(after[k] == before[k] for k in resources) and fds() == start:
                break
            await asyncio.sleep(0.01)
    edges = after["rpc_dependencies"]
    assert edges["active"] == 0 and edges["rejected"] == edges["withdrawn"] == 1, edges
    return dict(
        services=images,
        order=order,
        go=go,
        dependencies=edges,
        go_fds=[start, fds()],
        resources={k: [before[k], after[k]] for k in resources},
    )


async def _session(process, wire, token, graph, work, args, exercise):
    client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(wire))))
    try:
        hello = await client.hello(token, requires_ns_root=False, accept_exit_ack=True)
        assert hello["kernel_pid"] == process.pid and hello["version"] == graph.version
        assert hello["proc_handle"] and hello["ns_root_handle"] is None
        assert not (await client.process_snapshot())["domains"]
        manager = ServiceManager(client, graph.services, names=graph.names)
        monitor = asyncio.create_task(manager.watch())
        try:
            result = await exercise(manager, graph, work, process.pid, args)
        finally:
            try:
                await runtime._end_monitor(manager, monitor)
            finally:
                stopped, exit_code = await runtime._close_system(manager, client, process)
        report = client.shutdown_report
        assert not exit_code and not report["unfinished"]
        assert report["children_reaped"] and report["clean"]
        result.update(stopped=stopped, clean=True, exit_code=exit_code)
        return result
    finally:
        await client.aclose()


async def _run(args, work, js):
    target, entry = _inputs(args)
    shutil.copyfile(FIXTURES / "order.mjs", js)
    graph = _graph(args, work, js, entry)
    return await _run_graph(target, graph, work, args, _exercise)


async def _run_graph(target, graph, work, args, exercise):
    # 与进程对照使用同一套受信制品入口。生产发行计划和系统包不在这里切换。
    cfg = work / "host.json"
    cfg.write_text(json.dumps(graph.host))
    report = work / "report.json"
    token = secrets.token_hex(16)
    own, peer = Pipe()
    with own, select_target(target):
        with peer:
            process = await launch_test_kernel(
                "--config",
                str(cfg),
                "--report",
                str(report),
                "--control-fd",
                str(peer.fileno()),
                "--control-token",
                token,
                "--distribution-version=" + graph.version,
                pass_fds=(peer.fileno(),),
                cwd=work,
                env={
                    **os.environ,
                    "PYTHONPATH": "",
                    "PYTHONNOUSERSITE": "1",
                    "GHRAH_KERNEL_IPC": args.mode,
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
        try:
            async with asyncio.timeout(30):
                result = await _session(process, own, token, graph, work, args, exercise)
        finally:
            own.close()
            await runtime._reap_kernel(process)
    final = json.loads(report.read_bytes())
    assert all(d["reaped"] for d in final["domains"])
    assert not final["errors"] and not final["unhandled_policy"]
    keys = (
        "domains_live",
        "handles",
        "objects",
        "invocations",
        "inflight",
        "sessions_active",
        "channels",
        "event_records",
        "pending_subscriptions",
        "queued_events",
        "pipe_fds",
        "io_waiters",
        "event_waiters",
        "supervision_waiters",
        "mapping_reserved_bytes",
        "policy_requests",
    )
    counts = {k: final["stats"][k] for k in keys}
    assert not any(counts.values()), counts
    assert all(
        not Path(f"/proc/{p['pid']}").exists()
        for p in [*result["services"].values(), *target.processes]
    )
    result.update(
        backend=args.backend,
        mode=args.mode,
        lock=args.lock_sha256,
        counts=counts,
        kernel=target.processes,
    )
    return result


def main() -> None:
    """显式锁定受测输入，只向新路径写入完整结果。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("dist", "lock", "candidate", "node", "go", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--lock-sha256", required=True)
    parser.add_argument("--backend", choices=("python", "rust"), required=True)
    parser.add_argument("--mode", choices=("threaded", "nonblocking"), required=True)
    args = parser.parse_args()
    if not __debug__ or not sys.flags.isolated or sys.prefix == sys.base_prefix:
        parser.error("请使用隔离 wheel 环境的 python -IB")
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory(dir=args.node) as js:
        result = asyncio.run(_run(args, Path(root), Path(js) / "order.mjs"))
    with args.out.open("x") as output:
        json.dump(result, output, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
