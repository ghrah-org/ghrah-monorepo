# SPDX-License-Identifier: Apache-2.0
"""使用指定安装代的管理器、真实服务图与进程入口，独立收集双端运行证据。"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from ghrah_service_manager import runtime
from ghrah_service_manager.runtime_plan import load_runtime_plan

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from traffic import business, schedule  # noqa: E402


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _identity(tree, name, backend, ready, expected):
    pid = ready["kernel_pid"]
    proc = Path("/proc") / str(pid)
    assert int((proc / "stat").read_text().rsplit(")", 1)[1].split()[1]) == os.getpid()
    exe = (proc / "exe").resolve()
    if backend == "rust":
        assert exe == tree / "packages/ghrah-kernel-rs/bin/ghrah-kernel-rs"
        assert _hash(exe) == expected == ready["kernel"]["sha256"]
        assert ready["handshake"]["management"]
    else:
        assert exe.samefile(sys.executable)
        assert (proc / "cmdline").read_bytes().split(b"\x00")[1:4] == [
            b"-m",
            b"ghrah_kernel",
            b"_kernel",
        ]
    return {
        "pid": pid,
        "exe": str(exe),
        "sha256": _hash(exe),
        "generation": tree.name,
        "backend": backend,
        "profile": name,
        "affinity": sorted(os.sched_getaffinity(pid)),
    }


async def _run(args, work):
    tree = args.tree.resolve()
    out = args.output.resolve()
    plan = tree / "runtime-plan.json"
    config = json.loads(args.config.read_bytes())
    case = config["cases"][args.case]
    name = case["profile"]
    assert Path(sys.prefix).resolve().is_relative_to(tree)
    assert _hash(plan) == config["plans"][name][args.backend]
    assert tree.name == config["generations"][name][args.backend]
    assert _hash(tree / "runtime-requirements.txt") == config["requirements"][name][args.backend]
    original = load_runtime_plan(plan, data_root=work / "data", instance_root=work)
    distribution = original
    if case.get("variant"):
        from synthetic import distribution_for

        distribution = distribution_for(plan, original, out, case)
    events = []
    clients = []
    ready = asyncio.Event()
    stop = asyncio.Event()
    make_client = runtime.KernelClient

    def observe(rpc):
        client = make_client(rpc)
        clients.append(client)
        return client

    def capture(event, **details):
        events.append(dict(event=event, **details))
        ready.set()

    runtime.KernelClient = observe
    runtime.emit = capture
    task = asyncio.create_task(
        runtime.run_system(distribution, stop, control_socket=work / "control")
    )
    sampler = None
    try:
        await asyncio.wait_for(ready.wait(), 60)
        row = events[0]
        assert row["event"] == "ready", row
        identity = _identity(tree, name, args.backend, row, config["native"])
        (client,) = clients
        if not case.get("variant"):
            assert sorted(row.get("services", {})) == sorted(json.loads(plan.read_bytes())["boot"])
            request = await business(name, row, client)
            for i in range(2):
                await request(i)
        else:
            await asyncio.wait_for(_until(out / "opened"), 30)

        async def control(i):
            current = await client.process_snapshot()
            assert len(current["domains"]) == row["service_count"]

        await control(0)
        data = dict(
            identity=identity,
            wall_ns=time.time_ns(),
            case=args.case,
            config=_hash(args.config),
            plan=_hash(plan),
            clock_ticks=os.sysconf("SC_CLK_TCK"),
            before=await client.process_snapshot(),
        )
        sampler = await asyncio.create_subprocess_exec(
            sys.executable, "-IB", str(HERE / "sample.py"), str(os.getpid()), str(out)
        )
        start = time.monotonic_ns() + 700_000_000
        steps = []
        for label, seconds, rate in case[args.stage]:
            steps.append(
                dict(
                    label=label, seconds=seconds, rate=rate, start=start, control=config["control"]
                )
            )
            start += seconds * 1_000_000_000
        data["steps"] = steps
        (out / "plan.tmp").write_text(json.dumps(data))
        (out / "plan.tmp").rename(out / "plan.json")
        driving = (
            _until(out / "done")
            if case.get("variant")
            else schedule(out, steps, request, case.get("cap", config["cap"]))
        )
        async with asyncio.timeout(15 + sum(s["seconds"] for s in steps)):
            await asyncio.gather(driving, schedule(out, steps, control, 1, control=True))
        await asyncio.sleep(max(0, (start - time.monotonic_ns()) / 1e9) + 2)
        await control(0)
        (out / "after.json").write_text(json.dumps(await client.process_snapshot()))
    finally:
        (out / "finish").touch()
        try:
            if sampler is not None:
                assert await asyncio.wait_for(sampler.wait(), 5) == 0
        finally:
            stop.set()
            code = await asyncio.wait_for(task, 45)
            (out / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2))
    assert code == 0 and [e["event"] for e in events] == ["ready", "stopped"]
    end = events[-1]
    assert end["kernel_exit_code"] == end["service_count"] == 0
    if args.backend == "rust":
        assert end["clean"] and end["children_reaped"] and end["domains_live"] == 0
    all_pids = {
        r[0]
        for line in (out / "samples.jsonl").read_text().splitlines()
        for r in json.loads(line)[2]
    }
    assert not any(Path(f"/proc/{pid}").exists() for pid in all_pids - {os.getpid()})
    (out / "reaped").write_text(json.dumps(sorted(all_pids)))


async def _until(file):
    while not file.exists():
        await asyncio.sleep(0.01)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tree", "config", "output"):
        parser.add_argument(key, type=Path)
    for key in ("case", "backend", "stage"):
        parser.add_argument(key)
    options = parser.parse_args()
    if not __debug__:
        parser.error("核验需要启用断言")
    options.output.mkdir()
    with TemporaryDirectory(prefix="kp-") as tmp:
        os.environ["HOME"] = tmp
        asyncio.run(_run(options, Path(tmp)))
