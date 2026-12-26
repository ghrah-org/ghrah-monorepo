# SPDX-License-Identifier: Apache-2.0
"""用代内解释器和真实管理器运行独立消费者图。不得修改正式运行计划或替换内核。"""

import argparse
import asyncio
import hashlib
import itertools
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ghrah_service_manager import control, runtime
from ghrah_service_manager.manifest import _assemble_manifest, _python_caller_modes
from ghrah_service_manager.runtime_plan import load_runtime_plan

FIXTURES = Path(__file__).resolve().parent / "kernel_consumers"


def _hash(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def _distribution(tree, work, binary, node):
    file = tree / "runtime-plan.json"
    plan = json.loads(file.read_bytes())
    assert plan["id"] == "core-minimal"
    original = load_runtime_plan(file, data_root=work / "data", instance_root=work)
    names = plan["services"]["names"]
    providers = {
        "names": {
            "provider": names["provider"],
            "kind": names["kind"],
            "launch": {"module": names["entry"]["module"]},
            "schemes": names["schemes"],
        }
    }
    settings = {}
    for key in ("go", "go-client", "go-denied", "go-mismatch", "python", "node", "python-client"):
        directory = work / "exchange" / key
        directory.mkdir(parents=True)
        settings[key] = {"exchange": str(directory)}
        program, args = str(binary), ()
        if key.startswith("python"):
            program, args = sys.executable, ("-IB", str(FIXTURES / "python_probe.py"))
            settings[key]["target"] = "go" if key == "python" else "node"
        elif key == "node":
            program, args = shutil.which("node"), (str(node),)
        contract = "experiment.mismatch/v1" if key == "go-mismatch" else "experiment.sdk-probe/v1"
        providers[key] = {
            "provider": key,
            "kind": key,
            "requires_ready": ["names"],
            "launch": {"module": None, "executable": program, "arguments": args},
            "schemes": {
                "lifecycle": {"contract": "ghrah.service-lifecycle/v1", "actions": ["ready"]},
                "probe": {
                    "contract": contract,
                    "actions": ["echo", "delay"] if not key.startswith("python") else ["echo"],
                },
            },
            "bindings": {
                "probe": {
                    "path": "/sdk-probe/" + key,
                    "scheme": "probe",
                    "scope": "system",
                    "namespace": "system",
                }
            },
        }
    access = [
        {"subject": source, "resource": target, "actions": actions}
        for source, target, actions in (
            ("python", "go", ["echo"]),
            ("node", "python", ["echo"]),
            ("python-client", "node", ["echo"]),
            ("go-client", "go", ["echo", "delay"]),
            ("go-client", "node", ["echo"]),
        )
    ]
    raw = {
        "version": original.version,
        "services": ["names"],
        "settings": settings,
        "access": access,
    }
    return _assemble_manifest(
        file,
        raw,
        providers,
        _python_caller_modes(raw, providers),
        None,
        kernel=original.kernel,
        names_service=original.names,
    )


def _restart_node(session, verify, original, pids):
    """在 Go 调用方保留旧引用期间停用 Node，确认授权随原实例失效。"""
    handle = session.command("open", path=verify.NODE_PATH, actions=["echo"])
    call = verify.invoke(session, handle, "before-stop")
    verify.completed(
        verify.wait(session, call), request="before-stop", target="node", caller="go-client"
    )
    session.control("disable", "node")
    verify.reaped(original["pid"])
    status = session.command("open", path=verify.NODE_PATH, errors={"PROVIDER_UNAVAILABLE"})
    stale = verify.wait(session, call)
    assert stale["value"] is None and stale["delivery_status"] in verify.RETIRED
    verify.close(session, call)
    new = session.control("enable", "node")
    pids.add(new["pid"])
    assert new["instance_id"] != original["instance_id"]
    rejected = session.command(
        "invoke", reference=handle["handle_id"], action="echo", errors=verify.RETIRED
    )
    reopened = session.command("open", path=verify.NODE_PATH, actions=["echo"])
    assert reopened["domain_id"] != handle["domain_id"]
    call = verify.invoke(session, reopened, "after-restart")
    verify.completed(
        verify.wait(session, call), request="after-restart", target="node", caller="go-client"
    )
    verify.close(session, call)
    verify.close(session, reopened["handle_id"])
    return {
        "restart_instances": [original["instance_id"], new["instance_id"]],
        "unmounted": status,
        "old_handle": rejected,
        "old_result": stale["delivery_status"],
    }


def _exercise(args, work, ready):
    # 从显式提供的可信实验仓复用原 Go 验收断言。旧版 enable/disable 对应
    # 现行协议 start/stop。只对已经确认停止的回执转换旧接口的状态名称。
    sys.path.insert(0, str(args.go / "scripts"))
    import verify

    class Session(verify.System):
        def __init__(self):
            self.directory = work
            self.sequence = itertools.count()

        def command(self, op, service="go-client", errors=(), **args):
            # 当前命名根在启动时已保留服务路径，停用与崩溃都会撤下目标但保留路径。
            if op == "open" and errors == {"NOT_FOUND"} and args.get("path") == verify.GO_PATH:
                errors = {"PROVIDER_UNAVAILABLE"}
            return super().command(op, service, errors, **args)

        def control(self, action, service=None, *, succeeds=True):
            verb = {"enable": "start", "disable": "stop"}.get(action, action)
            reply = asyncio.run(control._request(str(work / "ctl"), verb, service))
            assert reply["ok"] is succeeds, (action, service, reply)
            if not succeeds:
                return reply["error"]
            result = reply["result"]
            if action == "disable":
                assert result["phase"] == "stopped"
                return {**result, "phase": "disabled"}
            return result

    session = Session()
    pid = ready["kernel_pid"]
    proc = Path(f"/proc/{pid}")
    image = (proc / "exe").resolve(strict=True)
    plan = json.loads((args.tree / "runtime-plan.json").read_bytes())
    native = plan["schema"] == 4
    if native:
        assert image == args.tree / plan["system"]["kernel"]
        assert _hash(image) == ready["kernel"]["sha256"] == args.native_sha256
        assert ready["handshake"]["management"] and not ready["handshake"]["namespace_root"]
    else:
        assert image.samefile(sys.executable)
        assert (proc / "cmdline").read_bytes().split(b"\0")[1:4] == [
            b"-m",
            b"ghrah_kernel",
            b"_kernel",
        ]
    assert int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1]) == os.getpid()
    pids = {pid, ready["services"]["names"]["pid"]}
    services = {}
    receipts = {}
    for key in ("go", "go-client", "go-denied", "python", "node", "python-client"):
        state = session.control("enable", key)
        child = state["pid"]
        pids.add(child)
        path = Path(f"/proc/{child}")
        assert int((path / "stat").read_text().rsplit(")", 1)[1].split()[1]) == pid
        expected = (
            args.binary
            if key.startswith("go")
            else shutil.which("node")
            if key == "node"
            else sys.executable
        )
        assert (path / "exe").samefile(expected)
        services[key] = state
        if key.startswith("go"):
            assert verify.read_json(session.exchange(key, "process.json")) == {
                "pid": child,
                "principal": verify.principal(key),
            }
        else:
            target = {"python": "go", "node": "python", "python-client": "node"}[key]
            request = ("node" if key == "node" else "python") + "-to-" + target
            receipt = verify.read_json(session.exchange(key, "receipt.json"))
            verify.completed(receipt, request=request, target=target, caller=key)
            receipts[request] = receipt["value"]
    mismatch = session.control("enable", "go-mismatch", succeeds=False)
    assert mismatch == ("CONTRACT_MISMATCH" if native else "方案包与提供者声明不一致"), mismatch
    verify.reaped(verify.read_json(session.exchange("go-mismatch", "process.json"))["pid"])
    assert session.control("status")["go-mismatch"]["phase"] == "failed"
    handle, effects = verify.check_calls(session, services["go-client"]["pid"])
    node = _restart_node(session, verify, services["node"], pids)
    verify.check_lifecycle(session, services["go"], handle, effects, pids)
    receipts["go-to-node"] = effects["go_to_node"]["value"]
    return {
        "generation": args.tree.name,
        "backend": "rust" if native else "python",
        "kernel": str(image),
        "kernel_pid": pid,
        "sha256": _hash(image),
        "calls": receipts,
        "mismatch": mismatch,
        "node": node,
        "pids": sorted(pids),
        "go": {
            k: effects[k]
            for k in (
                "denied_subject",
                "denied_action",
                "denied_invoke",
                "wait_timeout_and_out_of_order",
                "client_fd_count",
                "unmounted",
                "old_handle",
                "old_result",
                "restart_instances",
                "unmounted_after_crash",
            )
        },
        "cancel": effects["cancel"]["receipt"]["settlement_state"],
        "crash": effects["crash_receipt"]["delivery_status"],
    }


async def _run(args, work, probe_root):
    assert Path(sys.prefix).resolve().is_relative_to(args.tree)
    module = args.node / "node_modules/@ghrah/kernel-node"
    package = json.loads((module / "package.json").read_bytes())
    assert package["name"] == "@ghrah/kernel-node"
    probe = probe_root / "node_probe.mjs"
    shutil.copyfile(FIXTURES / probe.name, probe)
    distribution = _distribution(args.tree, work, args.binary, probe)
    events = []
    ready = asyncio.Event()
    stop = asyncio.Event()
    emit = runtime.emit

    def capture(kind, **details):
        events.append({"event": kind, **details})
        ready.set()

    runtime.emit = capture
    task = asyncio.create_task(runtime.run_system(distribution, stop, control_socket=work / "ctl"))
    try:
        await asyncio.wait_for(ready.wait(), timeout=25)
        assert events[0]["event"] == "ready", events
        record = await asyncio.to_thread(_exercise, args, work, events[0])
    finally:
        stop.set()
        try:
            code = await asyncio.wait_for(task, timeout=30)
        finally:
            runtime.emit = emit
            print([(e["event"], e.get("error")) for e in events], file=sys.stderr)
    assert code == 0 and [e["event"] for e in events] == ["ready", "stopped"]
    end = events[-1]
    assert end["kernel_exit_code"] == end["service_count"] == 0
    if record["backend"] == "rust":
        assert end["clean"] and end["children_reaped"] and end["domains_live"] == 0
    assert not any(Path(f"/proc/{pid}").exists() for pid in record["pids"])
    record.update(
        reaped=True,
        events=["ready", "stopped"],
        plan_sha256=_hash(args.tree / "runtime-plan.json"),
        go_sha256=_hash(args.binary),
        go_checks_sha256=_hash(args.go / "scripts/verify.py"),
        node_sdk=package["version"],
        node_modules={p.name: _hash(p) for p in sorted((module / "src").glob("*.mjs"))},
        kernel_ipc_override=os.getenv("GHRAH_KERNEL_IPC"),
        service_count=end["service_count"],
        kernel_exit_code=end["kernel_exit_code"],
    )
    args.out.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tree", "go", "binary", "node", "out"):
        parser.add_argument(key, type=lambda value: Path(value).resolve())
    parser.add_argument("native_sha256")
    arguments = parser.parse_args()
    if not __debug__ or arguments.out.exists():
        parser.error("需要启用断言并提供新回执路径")
    with (
        tempfile.TemporaryDirectory(prefix="interop-") as directory,
        tempfile.TemporaryDirectory(dir=arguments.node) as probe_root,
    ):
        asyncio.run(_run(arguments, Path(directory), Path(probe_root)))
