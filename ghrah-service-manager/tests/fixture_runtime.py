# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""用源码夹具驱动真实 Init 和 Kernel 的回归入口。"""

import argparse
import asyncio
import signal
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from fixture_manifest import load_manifest
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_service_manager.manifest import Distribution
from ghrah_service_manager.runtime import emit, run_system


async def run_empty_system(version: str, stop: asyncio.Event) -> int:
    """运行空服务图，确认内核退出后返回状态。"""
    subject = Subject("ghrah", "init", "service")
    identities = StaticIdentityConfig((subject,), (), (), (), GrantLifetime("instance"))
    host = {
        "identities": identities.to_dict(),
        "launches": [],
        "callers": {"control": asdict(identities.bind(subject.ref, None))},
    }
    return await run_system(Distribution(version, (), {}, host), stop)


async def _run(
    manifest: Path | None,
    control_socket: Path | None,
) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGINT,) if sys.platform == "win32" else (signal.SIGTERM, signal.SIGINT)
    previous: dict[int, Callable[..., object] | int | None] = {}
    for signum in signals:
        if sys.platform == "win32":
            previous[signum] = signal.signal(
                signum, lambda *_args: loop.call_soon_threadsafe(stop.set)
            )
        else:
            loop.add_signal_handler(signum, stop.set)
    try:
        try:
            distribution = load_manifest(manifest)
        except (OSError, ValueError) as exc:
            emit("failed", phase="manifest", error=str(exc))
            return 1
        if not distribution.services and control_socket is None:
            return await run_empty_system(distribution.version, stop)
        return await run_system(distribution, stop, control_socket=control_socket)
    finally:
        for signum in signals:
            if sys.platform == "win32":
                signal.signal(signum, previous[signum] or signal.SIG_IGN)
            else:
                loop.remove_signal_handler(signum)


def main() -> int:
    """装配测试服务图并启动真实进程。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--control-socket", type=Path)
    args = parser.parse_args()
    return asyncio.run(_run(args.fixture, args.control_socket))


if __name__ == "__main__":
    raise SystemExit(main())
