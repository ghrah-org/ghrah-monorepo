# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立 Kernel 宿主，控制连接关闭后回收本轮所有直属服务。"""

import json
import os
from dataclasses import asdict
from multiprocessing.connection import Connection
from pathlib import Path

from .endpoint import managed_unix_ipc_default, unix_endpoint_factory
from .integration.assembly import host_configuration
from .kernel.runtime import Kernel
from .wire import MessageWire


async def run_kernel(
    control_fd: int,
    control_token: str,
    observer_fd: int | None,
    observer_token: str | None,
    report_path: str,
    peer_fd: int | None,
    peer_token: str | None,
    configuration: dict,
    *,
    version: str | None = None,
    control_wire: MessageWire | None = None,
) -> None:
    """校验受信连接并运行内核，退出时写入资源报告。"""
    catalog, bindings = host_configuration(configuration)
    endpoints: dict[str, tuple[int, str]] = {}
    for name, fd, token in (
        ("control", control_fd, control_token),
        ("observer", observer_fd, observer_token),
        ("peer", peer_fd, peer_token),
    ):
        if fd is None and token is None and name not in bindings:
            continue
        if fd is None or fd < 0 or not token or name not in bindings:
            raise ValueError(f"预建连接 {name} 必须同时声明绑定、文件描述符和凭证")
        endpoints[name] = (fd, token)
    if len({fd for fd, _ in endpoints.values()}) != len(endpoints):
        raise ValueError("预建连接的文件描述符必须互不相同")
    setting = "GHRAH_KERNEL_IPC"
    mode = os.environ.get(setting)
    if mode is None:
        mode = managed_unix_ipc_default()
    endpoint_factory = unix_endpoint_factory(mode, setting=setting)
    kernel = Kernel(launch_catalog=catalog, version=version, endpoint_factory=endpoint_factory)
    try:
        for name, (fd, token) in endpoints.items():
            role = "bootstrap" if name == "control" else "observer"
            connection = control_wire if name == "control" and control_wire else Connection(fd)
            try:
                kernel.attach_caller(connection, token, role, **asdict(bindings[name]))
            except BaseException:
                connection.close()
                raise
        await kernel.stop.wait()
    finally:
        await kernel.aclose()
        Path(report_path).write_text(json.dumps(kernel.report(), ensure_ascii=False, indent=2))
