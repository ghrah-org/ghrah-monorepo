# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""对照普通调用与映射的固定观测值，不以某一端的即时结果为预期。"""

import asyncio
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from ghrah_kernel.client import RemoteError

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/kernel/rpc-payload/v1"
SEQUENCE = [(10, 42), (10, 70003), (70001, 42), (70001, 70003), (10, 42)]


async def observed(awaitable):
    """保留协议拒绝，超时、断连及其他未预期异常直接报错。"""
    try:
        return await awaitable
    except RemoteError as exc:
        return {
            "remote_error": exc.code,
            "receipt": exc.receipt is not None,
            "message": str(exc),
        }


def receipt(reply, invocation: str, size: int, multi: bool) -> dict:
    """校验调用关联与完整正文，报告只保留结算及交付信息。"""
    if isinstance(reply, dict) and "remote_error" in reply:
        return reply
    if multi:
        assert reply["target"] == {"kind": "invocation", "reference": invocation}
    else:
        reply = asdict(reply)
        reply["call_error"] = reply.pop("error")
    assert reply["invocation_id"] == invocation
    assert reply["value"] == ("x" * (size - 2) if size == 64000 else None)
    return {
        "state": reply["settlement_state"],
        "delivery": reply["delivery_status"],
        "dispatch": reply["dispatch_fact"],
        "effect": reply["effect_evidence"],
        "error": (reply["call_error"] or {}).get("code"),
        "policy": reply["policy_action_required"],
    }


async def invoke_vectors(client, handle: str) -> dict:
    """在普通调用入口重放共同样例，区分入口拒绝与已派发后的错误。"""
    vectors = json.loads((FIXTURES / "e1-vectors.json").read_bytes())
    results = {}
    for name in ("inline", "reference", "dual", "result hint"):
        sample = vectors[name]["envelope"]
        meta = {**sample["meta"], "handle": handle}
        body = sample["opaque_payload"]
        reply = await client.rpc.exchange(meta, None if body is None else bytes.fromhex(body))
        if reply.error:
            results[name] = {"rejected": reply.error.code}
            continue
        invocation = reply.meta["invocation_id"]
        try:
            call = await client.wait(invocation)
            if name == "inline":
                assert call.value["payload"] == json.loads(bytes.fromhex(body))
            results[name] = {
                "dispatch": call.dispatch_fact,
                "error": call.error.code if call.error else None,
            }
        finally:
            await client.close(invocation)
    return results


async def rpc_cases() -> dict:
    """外部会话观察内联边界，受管会话验证单名额下的双向选择。"""
    from _runtime_host import open_runtime

    data = {}
    async with open_runtime(rpc_payload="results") as host:
        c = host.observer
        data["policy_version"] = host.control.session.get("mapping_policy_version")
        handle = await c.open("/service")
        data.update(await invoke_vectors(c, handle))
        child = await observed(c.dup(handle, actions=["context"]))
        if "handle_id" in child:
            await c.close(child["handle_id"])
            data["dup"] = "ok"
        else:
            data["dup"] = child
        for size in (64000, 65300, 65537):
            invocation = await c.invoke(handle, "effect", {"result_bytes": size})
            targets = [
                {"kind": "system", "reference": c.session["system_events"]},
                {"kind": "invocation", "reference": invocation},
            ]
            single, multi = await asyncio.gather(
                observed(c.wait(invocation)), observed(c.wait_any(targets))
            )
            data[f"wait/{size}"] = receipt(single, invocation, size, False)
            data[f"wait_any/{size}"] = receipt(multi, invocation, size, True)
            again = await observed(c.wait(invocation))
            assert receipt(again, invocation, size, False) == data[f"wait/{size}"]
            await c.close(invocation)
        data["effects"] = await c.call(handle, "context", {"effect_count": True})
        await c.close(handle)
        handle = await c.open("/agent")
        for index, (padding, size) in enumerate(SEQUENCE, 1):
            reply = await observed(
                c.call(handle, "outbound", {"input_size": padding, "result_bytes": size})
            )
            data[f"outbound/{index}"] = (
                reply if "remote_error" in reply else [reply["count"], reply["size"]]
            )
        await c.close(handle)
        stats = await host.control.stats()
        for key in (
            "rpc_requests_created",
            "rpc_results_created",
            "mapping_reserved_bytes",
        ):
            data[key] = stats.get(key)
    return data


async def mapping_cases() -> dict:
    """用独立夹具直接探测共享映射，避免被普通 RPC 的句柄派生阻塞。"""
    from _mechanism.bootstrap import open_service_chain
    from _mechanism.mocks.mapping import WINDOW_BYTES

    path = "/scheme/mapping/demo"
    async with open_service_chain(
        kernel_env={"GHRAH_MAPPING_WINDOW_BYTES": str(WINDOW_BYTES)}
    ) as host:
        producer = await host.start_service("source", "mapping")
        await host.mount(path, producer, "mapping")
        reader = await host.start_service("reader", "mapping")
        handle = reader["scheme_handles"]["mapping"]

        async def probe(**args):
            return await observed(host.control.call(handle, "probe", args))

        # 精确命中挂载点时，命名服务重定向的剩余路径为空。单独测寻址，
        # 用非空的等价资源路径测试交接，以免寻址失败遮住后面的差异。
        opened = {}
        for key, target in (("mount_root", path), ("mount_child", path + "/initial")):
            result = await observed(host.observer.open(target))
            if isinstance(result, str):
                await host.observer.close(result)
                result = "ok"
            opened[key] = result
        caps = await probe(mapping_capabilities=True)
        controls = await probe(mapping_controls=path + "/initial")
        snapshot = await probe(read_mapping=path + "/initial", capacity=WINDOW_BYTES)
        windows = await probe(read_mapping=path + "/stream", windows=True)
        return {
            **opened,
            "mapping_controls": controls,
            "reader": {k: caps[k] for k in ("version", "backend", "modes")}
            if caps and "version" in caps
            else caps,
            "snapshot": snapshot.get("digest", snapshot),
            "windows": windows.get("digest", windows),
        }


def expected() -> dict:
    """按上游夹具的固定数据与契约独立构造预期，防止两端同时退化。"""
    from _mechanism.mocks.mapping import WINDOW_BYTES

    stream = hashlib.sha256()
    for index in range(32):
        stream.update(bytes([index]) * WINDOW_BYTES)
    stream.update(bytes([32]) * 13)
    data = {
        "policy_version": 1,
        "inline": {"dispatch": "DISPATCHED", "error": None},
        "reference": {"rejected": "NOT_SUPPORTED"},
        "dual": {"rejected": "INVALID_ARGUMENT"},
        "result hint": {"rejected": "INVALID_ARGUMENT"},
        "mount_root": "ok",
        "mount_child": "ok",
        "mapping_controls": [True, False],
        "dup": "ok",
        "effects": 3,
        "reader": {
            "version": 1,
            "backend": "linux-memfd",
            "modes": ["snapshot", "window"],
        },
        "snapshot": hashlib.sha256(b"O" * WINDOW_BYTES).hexdigest(),
        "windows": stream.hexdigest(),
        "rpc_requests_created": 2,
        "rpc_results_created": 2,
        "mapping_reserved_bytes": 0,
    }
    for size in (64000, 65300, 65537):
        for mode in ("wait", "wait_any"):
            data[f"{mode}/{size}"] = {
                "state": "FAILED" if size == 65537 else "COMPLETED",
                "delivery": "MESSAGE_TOO_LARGE" if size == 65300 else "DELIVERED",
                "dispatch": "DISPATCHED",
                "effect": "PROVIDER_REPORTED_EFFECT",
                "error": "MESSAGE_TOO_LARGE" if size == 65537 else None,
                "policy": False,
            }
    for index, (_, size) in enumerate(SEQUENCE, 1):
        data[f"outbound/{index}"] = [3 + index, size]
    return data
