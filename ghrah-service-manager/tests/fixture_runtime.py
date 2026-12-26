# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""用源码夹具驱动真实 Init 和 Kernel 的回归入口。"""

import argparse
import asyncio
import signal
from dataclasses import asdict
from pathlib import Path

from fixture_manifest import load_manifest
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_service_manager.kernel_entry import PythonKernelEntry
from ghrah_service_manager.manifest import Distribution
from ghrah_service_manager.runtime import emit, run_system


async def run_empty_system(version: str, stop: asyncio.Event, kernel: PythonKernelEntry) -> int:
    """运行空服务图，确认内核退出后返回状态。"""
    subject = Subject("ghrah", "init", "service")
    identities = StaticIdentityConfig((subject,), (), (), (), GrantLifetime("instance"))
    host = {
        "identities": identities.to_dict(),
        "launches": [],
        "callers": {"control": asdict(identities.bind(subject.ref, None))},
    }
    return await run_system(Distribution(version, (), {}, host, kernel=kernel), stop)


async def _run(
    manifest: Path | None,
    control_socket: Path | None,
) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)
    for signum in signals:
        loop.add_signal_handler(signum, stop.set)
    try:
        try:
            distribution = load_manifest(manifest)
        except (OSError, ValueError) as exc:
            emit("failed", phase="manifest", error=str(exc))
            return 1
        if not distribution.services and control_socket is None:
            return await run_empty_system(distribution.version, stop, distribution.kernel)
        return await run_system(distribution, stop, control_socket=control_socket)
    finally:
        for signum in signals:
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
