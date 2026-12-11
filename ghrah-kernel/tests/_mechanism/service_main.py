# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管服务入口，Provider 与 Caller 分别持有独立连接。"""

import argparse
import asyncio
import signal
import sys

from ghrah_kernel.worker import connect_worker

from .contracts import SERVICE_SCHEMES
from .permission_fixtures import PermissionFixtures
from .provider import ServiceProvider


async def run_service(kind, fixture):
    if fixture in ("ignore_term", "spin"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    async with connect_worker(
        requires_ns_root=False,
        accept_channels=kind == "ability",
        accept_shared_mapping=kind == "mapping",
    ) as worker:
        await serve(kind, fixture, worker)


async def serve(kind, fixture, worker):
    caller, provider, enrollment = worker.caller, worker.endpoint, worker.enrollment
    stream_task = None
    try:
        if kind == "mapping":
            from .mocks.mapping import mapping_provider

            await mapping_provider(provider, enrollment, caller).serve()
            return
        resolver = None
        fixtures = PermissionFixtures()
        if kind == "namespace":
            from .mocks.namespace import NamespaceMock

            namespace = NamespaceMock()
            handlers, resolver = {"ns": {"bind": namespace.bind}}, namespace.resolve
        elif kind == "ability":
            from .mocks.ability import AbilityMock

            ability = AbilityMock(fixtures)
            handlers = ability.handlers()
        elif kind == "agent":
            from .mocks.agent import AgentMock

            agent = AgentMock(caller)
            handlers = {
                "agent": {
                    "run": agent.run,
                    "status": agent.status,
                    "attempt_register": agent.attempt_register,
                }
            }
        else:
            raise ValueError("未知服务种类")
        sdk = ServiceProvider(
            provider,
            enrollment,
            SERVICE_SCHEMES[kind],
            handlers,
            resolver=resolver,
            fixtures=fixtures,
            caller=caller,
        )
        if kind == "ability":
            from .mocks.stream_peer import StreamPeer

            ability.publisher = sdk.publish
            ability.disconnect = provider.aclose
            ability.stream_peer = StreamPeer(caller)
            stream_task = asyncio.create_task(ability.stream_peer.receive())
            if fixture in ("exit", "spin"):
                sdk.after_bind = lambda: ability.fault({"mode": fixture})
        try:
            await sdk.serve()
        except ConnectionError:
            if not fixtures.endpoint_dropped:
                raise
        if fixtures.endpoint_dropped:
            # 故障替身刻意保留活进程，验证端点损坏后的 Supervisor 回收策略。
            await asyncio.Event().wait()
    finally:
        if stream_task is not None:
            stream_task.cancel()
            await asyncio.gather(stream_task, return_exceptions=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", required=True)
    parser.add_argument("--fixture", default="normal")
    args, remaining = parser.parse_known_args()
    sys.argv[1:] = remaining
    asyncio.run(run_service(args.kind, args.fixture))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
