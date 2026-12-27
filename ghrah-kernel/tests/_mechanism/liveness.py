# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""真实服务端点的门闩。只用本地标记观测处理器，控制信封交给生产 Provider。"""

import asyncio
import time
from pathlib import Path

from ghrah_kernel.protocol import decode_envelope
from ghrah_kernel.provider import Provider, ProviderResult
from ghrah_kernel.worker import connect_worker

from .contracts import SERVICE_SCHEMES

REVOKED_BODY = "queued:" + "x" * 58993


async def barrier(path: Path, *, timeout: float = 3) -> None:
    """等待进程间标记，超时只负责使测试失败。"""
    async with asyncio.timeout(timeout):
        while not path.exists():
            await asyncio.sleep(0.002)


class PausedReader:
    """收到第一笔调用后停止取帧，保留进程和独立调用端。"""

    def __init__(self, endpoint, root):
        self.endpoint = endpoint
        self.root = root
        self.max_bytes = endpoint.max_bytes
        self.pause = False
        self.delayed = None
        self.aclose = endpoint.aclose

    async def receive(self) -> bytes:
        if self.pause:
            self.pause = False
            (self.root / "paused").touch()
            await barrier(self.root / "resume", timeout=30)
            if (self.root / "disconnect").exists():
                await self.endpoint.aclose()
                await barrier(self.root / "release", timeout=30)
        data = await self.endpoint.receive()
        frame = decode_envelope(data)
        if frame.meta["op"] == "invoke" and (self.root / "arm").exists():
            (self.root / "arm").unlink()
            self.pause = True
        if frame.meta["op"] == "cancel":
            (self.root / "notice").write_text(str(time.monotonic_ns()))
            if (self.root / "delay").exists():
                self.delayed = frame.req_id
        return data

    async def send(self, data: bytes, **kwargs) -> None:
        if self.delayed is not None and decode_envelope(data).req_id == self.delayed:
            await barrier(self.root / "ack", timeout=30)
            await self.endpoint.send(data, **kwargs)
            (self.root / "late").touch()
            return
        await self.endpoint.send(data, **kwargs)


async def serve() -> None:
    """Ability 占用名额，Agent 预先打开独立的 Ability 对象供回调使用。"""
    async with connect_worker() as worker, asyncio.TaskGroup() as tasks:
        kind = worker.configuration["kind"]
        root = Path(worker.configuration["root"])
        schemes = SERVICE_SCHEMES[kind]
        caller = worker.caller
        leaf = None
        complete = asyncio.Event()

        def opened(ctx, path):
            return {
                "result": "opened",
                "provider_object_id": path or "/",
                "actions": schemes[0]["actions"],
                "grant": {
                    "principal": ctx.principal,
                    "grant_id": "fixture",
                    "revision": 1,
                    "expiry": time.monotonic() + 60,
                    "allowed_actions": schemes[0]["actions"],
                    "transfer_policy": {"kind": "none"},
                    "depth_left": 0,
                },
            }

        async def relay():
            agent = await caller.open("/scheme/agent/demo", actions=["run"])
            try:
                assert await caller.call(agent, "run", "callback") == "leaf"
                complete.set()
            finally:
                await caller.close(agent)

        async def invoke(ctx, action, arg):
            nonlocal leaf
            if kind == "agent":
                if arg == "prepare":
                    leaf = await caller.open("/scheme/ability/main", actions=["echo"])
                    return ProviderResult("ready", "NO_EFFECT")
                ref = await caller.invoke(leaf, "echo", "leaf")
                try:
                    (root / "submitted").touch()
                    result = await caller.wait(ref, timeout_ms=3000)
                    assert result.value == "leaf"
                finally:
                    await caller.close(ref)
                    await caller.close(leaf)
                return ProviderResult(result.value, "NO_EFFECT")

            if isinstance(arg, str):
                if arg in ("forbidden", REVOKED_BODY):
                    (root / "forbidden").touch()
                if arg in ("overflow", "leaf"):
                    (root / arg).touch()
                return ProviderResult(arg, "NO_EFFECT")

            index = arg["index"]
            (root / f"entered-{index}").touch()
            try:
                if arg["mode"] == "hold":
                    # 兜底期限必须晚于测试侧观测超时，不能靠处理器自行退出腾出名额。
                    await barrier(root / "release", timeout=30)
                elif index == 0:
                    await barrier(root / "start")
                    if arg["mode"] == "defer":
                        tasks.create_task(relay())
                        return ProviderResult("pending", "NO_EFFECT")
                    await relay()
                else:
                    await complete.wait()
                return ProviderResult("ok", "NO_EFFECT")
            except asyncio.CancelledError:
                (root / f"interrupted-{index}").touch()
                if arg.get("ignore"):
                    await barrier(root / "release", timeout=30)
                raise
            finally:
                (root / f"exited-{index}").write_text(str(time.monotonic_ns()))

        endpoint = worker.endpoint
        if kind == "ability" and (root / "pressure").exists():
            endpoint = PausedReader(endpoint, root)
        await Provider(
            endpoint, worker.enrollment, schemes, open_handler=opened, invoke_handler=invoke
        ).serve()


if __name__ == "__main__":
    asyncio.run(serve())
