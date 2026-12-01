# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""读取发行版启动清单并运行 Init。"""

import argparse
import asyncio
import signal
import tomllib
from pathlib import Path

from .runtime import emit, run_empty_system


def load_version(path: Path) -> str:
    """读取空服务图清单，返回发行版版本。"""
    with path.open("rb") as stream:
        manifest = tomllib.load(stream)
    if set(manifest) != {"schema", "version", "services"}:
        raise ValueError("清单必须包含 schema、version 和 services")
    if type(manifest["schema"]) is not int or manifest["schema"] != 1:
        raise ValueError("清单 schema 必须是整数 1")
    version = manifest["version"]
    if not isinstance(version, str) or not version.strip() or "\0" in version:
        raise ValueError("发行版版本必须是非空字符串")
    if manifest["services"] != []:
        raise ValueError("当前启动入口要求 services = []")
    return version


async def _run(manifest: Path) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = (signal.SIGTERM, signal.SIGINT)
    for signum in signals:
        loop.add_signal_handler(signum, stop.set)
    try:
        try:
            version = load_version(manifest)
        except (OSError, ValueError) as exc:
            emit("failed", phase="manifest", error=str(exc))
            return 1
        return await run_empty_system(version, stop)
    finally:
        for signum in signals:
            loop.remove_signal_handler(signum)


def main() -> int:
    """运行清单指定的系统，并返回退出状态。"""
    parser = argparse.ArgumentParser(description="启动 ghrah 空服务图")
    parser.add_argument("--manifest", required=True, type=Path, help="发行版启动清单")
    return asyncio.run(_run(parser.parse_args().manifest))


if __name__ == "__main__":
    raise SystemExit(main())
