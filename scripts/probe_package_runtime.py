# SPDX-License-Identifier: Apache-2.0
"""用代内解释器启动真实服务，记录登记回执和发布结果，不保存句柄。"""

import argparse
import asyncio
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

from ghrah_kernel.kernel_client import KernelClient
from ghrah_service_manager import runtime, services
from ghrah_service_manager.runtime_plan import load_runtime_plan


def _observe(plan: dict, root: Path, ready: dict) -> dict:
    results = {}
    for key, publication in plan.get("observer_publications", {}).items():
        assert ready[key]["observer_publication"]["phase"] == "published"
        url = ready[publication["target"]]["details"]["observer_url"]
        module = publication["descriptor"]["module"]
        paths = {f"/components/{key}/{module}": root / publication["assets"] / module}
        for item in plan["services"][publication["target"]]["projections"]:
            if item["to"] == "/web_root":
                paths["/"] = root / item["path"] / "index.html"
            if item["to"] == "/style_root":
                paths["/shell/theme.css"] = root / item["path"] / "theme.css"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/observer/directory?schema=1", timeout=5) as response:
            directory = json.load(response)
        assert any(n["component"] == key for n in directory["nodes"]), key
        for path, source in paths.items():
            with opener.open(url + path, timeout=5) as response:
                content = response.read()
            assert content and content == source.read_bytes(), path
            results[path] = hashlib.sha256(content).hexdigest()
    return results


async def measure(root: Path, work: Path) -> dict:
    """使用一次性数据根复核服务实际登记的动作、域和就绪时的资源。"""
    file = root / "runtime-plan.json"
    plan = json.loads(file.read_bytes())
    assert Path(sys.prefix).resolve().is_relative_to(root)
    distribution = load_runtime_plan(file, data_root=work / "data", instance_root=work)
    observed, domains, http = {}, {}, {}
    events = []
    stop = asyncio.Event()
    activate = services.activate
    register = KernelClient.register
    emit = runtime.emit

    async def track(manager, key, service, instance, agent):
        domains[instance.domain_id] = key
        return await activate(manager, key, service, instance, agent)

    async def record(client, domain, schemes, key):
        result = await register(client, domain, schemes, key)
        name = domains[domain]
        assert name not in observed
        observed[name] = {
            "domain_id": domain,
            "schemes": {
                s["name"]: {"actions": s["actions"], "contract": s["contract"]} for s in schemes
            },
            "handle_names": sorted(result["scheme_handles"]),
            "reference_domains": {k: v["domain_id"] for k, v in result["scheme_refs"].items()},
        }
        return result

    def event(kind, **details):
        events.append(kind)
        if kind == "ready":
            try:
                ready = details.get("services", {})
                assert set(ready) == set(plan["boot"]) == set(observed)
                http.update(_observe(plan, root, ready))
            finally:
                stop.set()
        elif kind == "failed":
            print(details["error"], file=sys.stderr)
        elif kind == "stopped":
            assert details["kernel_exit_code"] == details["service_count"] == 0

    try:
        services.activate, KernelClient.register, runtime.emit = track, record, event
        async with asyncio.timeout(120):
            code = await runtime.run_system(distribution, stop)
    finally:
        services.activate, KernelClient.register, runtime.emit = activate, register, emit
    assert code == 0 and events == ["ready", "stopped"], events
    return {
        plan["id"]: {
            "plan_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "services": observed,
            "events": events,
            "http": http,
        }
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generation", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("验收需要启用断言")
    args.work.mkdir(parents=True)
    evidence = asyncio.run(measure(args.generation.resolve(), args.work.resolve()))
    (args.work / "observed.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
