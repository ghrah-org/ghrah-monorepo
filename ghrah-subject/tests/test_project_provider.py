import asyncio
import json
import secrets
from multiprocessing import Pipe
from pathlib import Path

import pytest
from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection
from ghrah_service_manager.manifest import load_manifest
from ghrah_service_manager.services import ServiceManager

ROOT = Path(__file__).resolve().parents[2]
BASE = "/scheme/project/default"
TEMPLATES = "/scheme/agent-template/default"


async def test_real_scheme_targets_scope_actions_and_survive_service_restart(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    for name in ("index.html", "style.css", "theme.css", "app.js", "vue.js", "project.js"):
        (assets / name).touch()
    demo = (ROOT / "examples/subject-project.toml").read_text()
    document = (
        demo.replace("../ghrah-", f"{ROOT}/ghrah-")
        .replace('".ghrah-data/subject-project"', json.dumps(str(tmp_path / "data")))
        .replace('"ghrah-observer-web/dist"', json.dumps(str(assets)))
        .replace('"ghrah-web-style/dist"', json.dumps(str(assets)))
        .replace('"ghrah-subject/web/dist"', json.dumps(str(assets)))
        .replace(
            '"workspace_update", "workspace_detach",',
            '"workspace_update", "workspace_detach", "template_create", "template_get",',
        )
    )
    manifest = tmp_path / "edition.toml"
    manifest.write_text(document)
    distribution = load_manifest(manifest)
    catalog, _ = host_configuration(distribution.host)
    kernel = Kernel(launch_catalog=catalog, version=distribution.version)
    clients = []

    async def connect(name, role):
        own, peer = Pipe()
        token = secrets.token_hex(16)
        kernel.attach_caller(
            peer,
            token,
            role,
            principal=Subject("ghrah", name, "service").ref,
            resolution_scope="system",
        )
        client = KernelClient(RpcClient(AsyncEndpoint(MessageConnection(own))))
        clients.append(client)
        await client.hello(token, requires_ns_root=role != "bootstrap")
        return client

    try:
        admin = await connect("init", "bootstrap")
        manager = ServiceManager(admin, distribution.services)
        for key in distribution.initial:
            await manager.enable(key)
        observer = await connect("observer", "observer")
        denied = await connect("subject", "peer")
        with pytest.raises(RemoteError, match="显式许可"):
            await denied.open(BASE)
        root = await observer.open(BASE, actions=["project_create", "project_list"])
        first = await observer.call(root, "project_create", {"request_id": "one", "name": "甲"})
        second = await observer.call(root, "project_create", {"request_id": "two", "name": "乙"})
        rooms_a = f"{BASE}/projects/{first['project_id']}/rooms"
        rooms_b = f"{BASE}/projects/{second['project_id']}/rooms"
        scoped = await observer.open(rooms_a, actions=["room_create", "room_list"])
        with pytest.raises(RemoteError, match="归属不一致"):
            await observer.call(scoped, "room_list", {"project_id": second["project_id"]})
        room = await observer.call(scoped, "room_create", {"request_id": "room", "name": "会话"})
        with pytest.raises(RemoteError, match="没有该 Room"):
            await observer.open(f"{rooms_b}/{room['room_id']}")
        item = await observer.open(f"{rooms_a}/{room['room_id']}", actions=["room_get"])
        assert await observer.call(item, "room_get", {}) == room
        with pytest.raises(RemoteError, match="显式许可"):
            await denied.open(TEMPLATES, actions=["template_get"])
        template_handle = await observer.open(
            TEMPLATES, actions=["template_create", "template_get"]
        )
        template = await observer.call(
            template_handle,
            "template_create",
            {"request_id": "template", "config": {"namespace": "demo", "name": "template"}},
        )
        await manager.disable("subject")
        with pytest.raises(RemoteError):
            await observer.call(item, "room_get", {})
        await manager.enable("subject")
        current = await observer.open(rooms_a, actions=["room_list"])
        assert (await observer.call(current, "room_list", {}))["items"] == [room]
        reopened = await observer.open(TEMPLATES, actions=["template_get"])
        assert (
            await observer.call(
                reopened, "template_get", {"template_id": template["template_id"], "revision": 1}
            )
            == template
        )
        await manager.shutdown()
        await admin.shutdown()
    finally:
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))
