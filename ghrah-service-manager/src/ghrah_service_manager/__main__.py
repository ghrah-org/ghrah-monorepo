# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""读取发行版启动清单并运行 Init。"""

import argparse
import asyncio
import signal
from pathlib import Path

from .manifest import load_manifest
from .runtime import emit, run_empty_system, run_system
from .runtime_plan import load_runtime_plan


async def _run(
    manifest: Path | None,
    control_socket: Path | None,
    runtime_plan: Path | None,
    data_root: Path | None,
    instance_root: Path | None,
) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)
    for signum in signals:
        loop.add_signal_handler(signum, stop.set)
    try:
        try:
            if runtime_plan is not None:
                distribution = load_runtime_plan(
                    runtime_plan, data_root=data_root, instance_root=instance_root
                )
            else:
                distribution = load_manifest(manifest)
        except (OSError, ValueError) as exc:
            emit("failed", phase="manifest", error=str(exc))
            return 1
        if not distribution.services and control_socket is None:
            return await run_empty_system(distribution.version, stop)
        return await run_system(distribution, stop, control_socket=control_socket)
    finally:
        for signum in signals:
            loop.remove_signal_handler(signum)


def main() -> int:
    """运行清单指定的系统，并返回退出状态。"""
    parser = argparse.ArgumentParser(
        description="启动 ghrah 发行版",
        epilog="直接启动命令 ghrah-init 已弃用。已安装的发行版请使用 ghrah start <实例名>。",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path, help="旧版发行版启动清单")
    source.add_argument("--runtime-plan", type=Path, help="已构建的 runtime-plan.json")
    parser.add_argument("--data-root", type=Path, help="运行描述所需的数据根")
    parser.add_argument("--instance-root", type=Path, help="运行描述所需的实例根")
    parser.add_argument("--control-socket", type=Path, help="运行期管理套接字")
    arguments = parser.parse_args()
    if arguments.manifest and (arguments.data_root or arguments.instance_root):
        parser.error("--data-root 和 --instance-root 仅用于 --runtime-plan")
    return asyncio.run(
        _run(
            arguments.manifest,
            arguments.control_socket,
            arguments.runtime_plan,
            arguments.data_root,
            arguments.instance_root,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
