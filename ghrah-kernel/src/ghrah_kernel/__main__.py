# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立 Kernel 宿主入口；只解释系统管理会话，不装配业务场景。"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from .kernel_main import run_kernel


def main() -> int:
    parser = argparse.ArgumentParser(description="ghrah 应用微内核宿主")
    subcommands = parser.add_subparsers(dest="command", required=True)
    kernel = subcommands.add_parser("_kernel", help=argparse.SUPPRESS)
    transport = kernel.add_mutually_exclusive_group(required=True)
    transport.add_argument("--control-fd", type=int)
    transport.add_argument("--control-handle", type=int)
    kernel.add_argument("--control-token")
    for name in ("observer", "peer"):
        kernel.add_argument(f"--{name}-fd", type=int)
        kernel.add_argument(f"--{name}-token")
    kernel.add_argument("--report", required=True)
    kernel.add_argument("--config", required=True, help="受信宿主配置文件")
    kernel.add_argument("--distribution-version", help="当前发行版版本")
    args = parser.parse_args()
    if args.command == "_kernel":
        if args.control_handle is not None:
            if os.name != "nt" or args.control_token is not None:
                kernel.error("Windows 控制句柄通过管道交付启动凭证")
            from .windows_pipe import PipeMessages, WindowsPipe

            os.set_handle_inheritable(args.control_handle, False)
            with WindowsPipe(args.control_handle) as pipe:
                wire = PipeMessages(pipe)
                token = wire.receive().decode("ascii")
                _run(args, args.control_handle, token, wire)
            return 0
        if not args.control_token:
            kernel.error("Unix 控制描述符须提供启动凭证")
        _run(args, args.control_fd, args.control_token, None)
        return 0
    parser.error("未知子命令")
    return 2


def _run(args, control, token, wire):
    asyncio.run(
        run_kernel(
            control,
            token,
            args.observer_fd,
            args.observer_token,
            args.report,
            args.peer_fd,
            args.peer_token,
            json.loads(Path(args.config).read_text(encoding="utf-8")),
            version=args.distribution_version,
            control_wire=wire,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
