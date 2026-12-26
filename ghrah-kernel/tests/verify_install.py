# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""在独立 wheel 环境验证命名服务启动、Scope 与收尾，不导入测试夹具。"""

import asyncio
import importlib.util
import json
import math
import secrets
import sys
from multiprocessing import Pipe
from pathlib import Path

from ghrah_kernel.client import RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.contracts import NAMESPACE_SCHEMES
from ghrah_kernel.integration.grants import GrantLifetime
from ghrah_kernel.integration.identity import (
    ResolutionScope,
    ResourceNamespace,
    StaticIdentityConfig,
    Subject,
)
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.launch import LaunchCatalog, LaunchRecord
from ghrah_kernel.wire import MessageConnection


async def _inspect_from_node(kernel: Kernel, principal: str, script: Path) -> dict:
    token = secrets.token_hex(16)
    own, peer = Pipe(duplex=True)
    kernel.attach_caller(peer, token, "observer", principal=principal, resolution_scope="local")
    with own:
        process = await asyncio.create_subprocess_exec(
            "node",
            script,
            "--inspect",
            str(own.fileno()),
            pass_fds=(own.fileno(),),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
    try:
        async with asyncio.timeout(15):
            output, _ = await process.communicate(token.encode())
        if process.returncode:
            raise RuntimeError("Node SDK 调用命名服务失败")
        return json.loads(output)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def verify(node: Path | None = None) -> dict:
    """实际创建并注册命名服务进程，从普通连接打开自身解析根。"""
    assert importlib.util.find_spec("_mechanism") is None
    assert importlib.util.find_spec("ghrah") is None
    user, service = Subject("smoke", "user", "user"), Subject("smoke", "ns", "service")
    directory = StaticIdentityConfig(
        (user, service),
        (),
        (ResourceNamespace("workspace", user.ref),),
        (ResolutionScope("local", ("workspace",), (user.ref,)),),
        GrantLifetime("instance"),
    )
    record = LaunchRecord(
        "names",
        "namespace",
        "ghrah_kernel.integration.entry",
        directory.bind(service.ref, None),
        configuration=json.dumps(
            {"provider": "namespace", "identities": directory.to_dict(), "administrator": user.ref}
        ),
    )
    kernel = Kernel(launch_catalog=LaunchCatalog((record,)), version="0.3.0")
    clients = []

    def connect(role):
        own, peer = Pipe(duplex=True)
        token = secrets.token_hex(16)
        kernel.attach_caller(peer, token, role, principal=user.ref, resolution_scope="local")
        client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own))))
        clients.append(client)
        return client, token

    try:
        admin, token = connect("bootstrap")
        await admin.hello(token, requires_ns_root=False, accept_exit_ack=True)
        assert admin.exit_ack_enabled
        assert admin.session["version"] == "0.3.0"
        assert (await admin.call(admin.session["sys_handle"], "info", {}))["version"] == "0.3.0"
        domain = await admin.spawn("names", "namespace", spawn_key="once", entry_key="names")
        registration = await admin.register(domain["domain_id"], NAMESPACE_SCHEMES, "initial")
        user_client, token = connect("observer")
        await user_client.hello(token)
        receipt = await user_client._request(
            "open", base=user_client.session["ns_root_handle"], path="/"
        )
        assert receipt.meta["expiry"] == math.inf
        opened = receipt.meta["handle_id"]
        view = await user_client.call(opened, "inspect", {})
        assert view == {"scope": "local", "principal": user.ref, "paths": []}
        await user_client.close(opened)
        await user_client.aclose()
        if node is not None:
            other = await _inspect_from_node(kernel, user.ref, node)
            assert other == view
        for handle in registration["scheme_handles"].values():
            await admin.close(handle)
        terminal = await admin.kill(domain["domain_id"])
        assert terminal["reaped"]
        identity = {key: terminal[key] for key in ("service_key", "spawn_key", "domain_id")}
        assert await admin.call(admin.session["proc_handle"], "ack_exit", identity) == {
            **identity,
            "confirmed": True,
        }
        assert not (await admin.process_snapshot())["domains"]
        shutdown = await admin.shutdown()
        assert shutdown["version"] == "0.3.0" and shutdown["domain_count"] == 1
        assert shutdown["clean"] and shutdown["children_reaped"]
    finally:
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))
    report = kernel.report()
    assert not report["errors"] and report["stats"]["domains_live"] == 0
    assert all(domain["reaped"] for domain in report["domains"])
    return {"passed": True, "scope": view["scope"], "children_reaped": len(report["domains"])}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(verify(Path(sys.argv[1]) if sys.argv[1:] else None))))
