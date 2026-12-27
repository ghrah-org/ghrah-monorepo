# SPDX-License-Identifier: Apache-2.0
"""固定到达时刻，记录每次请求的调度延误、端到端耗时和失败原因。"""

import asyncio
import json
import struct
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ghrah_kernel.kernel_client import KernelClient


RECORD = struct.Struct("<IIII")


async def schedule(
    folder: Path,
    steps: list,
    request: Callable[[int], Awaitable[None]],
    cap: int,
    *,
    control: bool = False,
) -> None:
    """按单调时钟开环调度。超限时保留该次失败，突发与恢复之间不排空。"""
    now = time.monotonic_ns
    tasks = set()
    failures = Counter()
    errors = {}
    high = 0
    prefix = "control" if control else "load"
    with (folder / f"{prefix}.bin").open("xb") as out:

        def save(index, late, duration, reason=None):
            if reason:
                failures[reason] += 1
            code = errors.setdefault(reason, len(errors) + 1) if reason else 0
            out.write(RECORD.pack(index, late // 1000, duration // 1000, code))

        async def issue(index, due):
            start = now()
            reason = None
            try:
                async with asyncio.timeout(3):
                    await request(index)
            except Exception as err:
                reason = str(getattr(err, "code", None) or type(err).__name__)
                if reason not in failures:
                    print(prefix, reason, str(err)[:180], flush=True)
            save(index, start - due, now() - due, reason)

        index = 0
        for step in steps:
            rate = step["control"] if control else step["rate"]
            for pos in range(rate * step["seconds"]):
                due = step["start"] + pos * 1_000_000_000 // rate
                while (remaining := due - now()) > 0:
                    await asyncio.sleep(remaining / 1e9)
                if len(tasks) >= cap:
                    save(index, now() - due, now() - due, "LIMIT")
                else:
                    task = asyncio.create_task(issue(index, due))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                    high = max(high, len(tasks))
                index += 1
                if index % 16 == 0:
                    await asyncio.sleep(0)
        await asyncio.gather(*tasks)
    (folder / f"{prefix}.json").write_text(
        json.dumps(
            dict(total=index, errors=errors, failures=failures, peak_pending=high, end=now())
        )
    )


async def http(url: str, path: str, data: dict | None = None) -> dict:
    """通过 Observer 的真实本地 HTTP 接口访问服务，每次新建连接。"""
    host, port = url.removeprefix("http://").split(":")
    assert host == "127.0.0.1"
    reader, writer = await asyncio.open_connection(host, int(port))
    try:
        payload = b"" if data is None else json.dumps(data).encode()
        method = "GET" if data is None else "POST"
        writer.write(
            (
                f"{method} /api/{path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                "Connection: close\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n\r\n"
            ).encode()
            + payload
        )
        await writer.drain()
        head, body = (await reader.read()).split(b"\r\n\r\n", 1)
        if head.split()[1] != b"200":
            raise ValueError(head[:100])
        return json.loads(body)
    finally:
        writer.close()
        await writer.wait_closed()


async def business(
    name: str, ready: dict, client: KernelClient
) -> Callable[[int], Awaitable[None]]:
    """每个发行版固定一种只读事务，按实际返回内容确认完成。"""
    services = ready.get("services", {})
    if "observer" not in services:

        async def snapshot(i):
            domains = (await client.process_snapshot())["domains"]
            assert {d["service_key"] for d in domains} == set(services)

        return snapshot
    url = services["observer"]["details"]["observer_url"]
    if name == "agent-room":

        async def chat(i):
            assert (await http(url, "room/chat"))["turns"] == []

        return chat
    path = "subject/project/"
    project = await http(url, path + "project-create", {"name": "负载样本", "request_id": "bench"})
    project_id = project["project_id"]
    await http(
        url,
        path + "room-create",
        {"project_id": project_id, "name": "测试房间", "request_id": "room"},
    )

    async def read(i):
        if i % 2:
            items = (await http(url, path + "room-list", {"project_id": project_id}))["items"]
            assert len(items) == 1 and items[0]["name"] == "测试房间"
        else:
            items = (await http(url, path + "project-list", {}))["items"]
            assert len(items) == 1 and items[0]["project_id"] == project_id

    return read
