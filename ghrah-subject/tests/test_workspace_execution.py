import asyncio
import json
import os
import secrets
import shlex
from multiprocessing import Pipe
from pathlib import Path
from time import time
from uuid import uuid4

import pytest
from fixture_manifest import load_manifest
from ghrah.ability.package.definition import parse_definition
from ghrah.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.agents.directory import AgentTemplate
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_kernel.client import RemoteError, RpcClient
from ghrah_kernel.endpoint import AsyncEndpoint
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel.runtime import Kernel
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.wire import MessageConnection
from ghrah_service_manager.services import ServiceManager
from ghrah_subject.agent_runtime.workspace import WorkspaceClient, call_provider
from ghrah_subject.fs_tools import read as scoped_read
from ghrah_subject.workspace_tools import workspace_definitions

ROOT = Path(__file__).resolve().parents[2]
BASE = "/scheme/project/default"


async def test_workspace_sandbox_and_preview_through_core_kernel_and_subject(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    for name in ("index.html", "style.css", "theme.css", "app.js", "vue.js", "project.js"):
        (assets / name).touch()
    document = (
        (ROOT / "examples/subject-project.toml")
        .read_text()
        .replace("../ghrah-", f"{ROOT}/ghrah-")
        .replace(
            f'"{ROOT}/ghrah-subject/component.toml",',
            f'"{ROOT}/ghrah-subject/component.toml",\n'
            f'    "{ROOT}/ghrah-subject/core-management.toml",',
        )
        .replace('".ghrah-data/subject-project"', json.dumps(str(tmp_path / "data")))
        .replace(
            "[settings.subject]\n",
            "[settings.subject]\nworkspace_shell_timeout_seconds = 4\n",
        )
        .replace('"ghrah-observer-web/dist"', json.dumps(str(assets)))
        .replace('"ghrah-web-style/dist"', json.dumps(str(assets)))
        .replace('"ghrah-subject/web/dist"', json.dumps(str(assets)))
        .replace(
            '"workspace_update", "workspace_detach",',
            '"workspace_update", "workspace_detach", '
            '"workspace_agent_get", "workspace_agent_configure",',
        )
        + """
[[access]]
subject = "core-abilities"
resource = "subject"
actions = [
    "workspace_run_start", "workspace_run_stop", "workspace_file_scope",
    "workspace_permission_preview", "workspace_shell_execute",
]
"""
    )
    manifest = tmp_path / "workspace.toml"
    manifest.write_text(document)
    distro = load_manifest(manifest)
    catalog, _ = host_configuration(distro.host)
    kernel = Kernel(launch_catalog=catalog, version=distro.version)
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
        manager = ServiceManager(admin, distro.services)
        for name in distro.initial:
            await manager.enable(name)
        operator = await connect("observer", "observer")
        host = await connect("core-abilities", "peer")
        other_host = await connect("core-abilities", "peer")

        async def invoke(path, action, arguments):
            handle = await operator.open(path, actions=[action])
            try:
                return await operator.call(handle, action, arguments)
            finally:
                await operator.close(handle)

        primary = await invoke(BASE, "project_create", {"request_id": "one", "name": "甲"})
        foreign = await invoke(BASE, "project_create", {"request_id": "two", "name": "乙"})
        primary, foreign = primary["project_id"], foreign["project_id"]
        source, private, alternate = (
            tmp_path / name for name in ("source", "foreign", "alternate")
        )
        cwd, output = source / "work", source / "work" / "out"
        output.mkdir(parents=True)
        private.mkdir()
        alternate.mkdir()
        (cwd / "input").write_text("visible")
        (private / "secret").write_text("private")
        (cwd / "link").symlink_to(private / "secret")

        async def mount(project, path, number):
            return await invoke(
                f"{BASE}/projects/{project}/workspaces",
                "workspace_attach",
                {
                    "request_id": path.name,
                    "expected_revision": number,
                    "name": path.name,
                    "path": str(path),
                },
            )

        first = await mount(primary, source, 0)
        second = await mount(primary, alternate, 1)
        other = await mount(foreign, private, 0)
        with pytest.raises(RemoteError, match="受保护"):
            await mount(primary, tmp_path / "data", 2)

        approval_request = []
        change_on_approval = None

        async def approve(payload):
            approval_request.append(payload)
            if change_on_approval:
                await configure([], change_on_approval)
            return True

        adapter = WorkspaceClient(host, BASE, approve)
        isolated = WorkspaceClient(other_host, BASE)
        shell = ToolRef("ghrah.shell", "0.1.0", "execute_command")
        definition_source = next(
            item
            for item in workspace_definitions("subject")["subject"]["packages"]
            if item["package"] == shell.package
        )
        operation = parse_definition(
            Path(definition_source["definition"]).read_text(), source=shell.package
        ).operations[shell.member]
        with open_core(tmp_path / "core.sqlite3", templates=[AgentTemplate("test")]) as core:
            core.abilities.catalog.install(
                AbilityPackage(
                    shell.package,
                    shell.version,
                    (ToolSpec(shell.member, operation.description, operation.input_schema),),
                )
            )
            shell_handler = adapter.shell_handler(core, shell, operation.input_schema)
            agent = core.agents.create("agent", "test").agent_id
            run = core.agents.attach_run(agent, uuid4().hex)
            path = f"{BASE}/projects/{primary}/agents/{agent}/workspace"

            async def configure(writes, number, selected=first["workspace_id"]):
                return await invoke(
                    path,
                    "workspace_agent_configure",
                    {
                        "expected_revision": number,
                        "read_roots": [str(source), str(alternate)],
                        "write_roots": list(map(str, writes)),
                        "override": {"workspace_id": selected, "subpath": "work"}
                        if selected == first["workspace_id"]
                        else {"workspace_id": selected},
                    },
                )

            with pytest.raises(RemoteError, match="工作挂载不可用"):
                await configure([], 2, other["workspace_id"])
            with pytest.raises(RemoteError, match="超出项目挂载"):
                await configure([private], 2)
            inherited = await invoke(path, "workspace_agent_get", {})
            assert inherited["next_start"] == str(source) and inherited["current"] is None
            await configure([], 2)
            started = await adapter.start(primary, run)
            assert started["current"] == str(cwd)
            with pytest.raises(RemoteError):
                await operator.open(path + "/shell", actions=["workspace_shell_execute"])
            with pytest.raises(CoreError, match="运行绑定已失效"):
                await isolated.start(primary, run)
            with pytest.raises(CoreError, match="其他 Project"):
                await WorkspaceClient(host, BASE).start(foreign, run)
            core.abilities.grant(agent, shell)
            assert (
                scoped_read(await adapter.file_scope(run), "read_file", {"file_path": "input"})[
                    "content"
                ]
                == "visible"
            )

            async def execute(command, **options):
                return await shell_handler(run, {"command": command, **options})

            preview = await adapter.preview(run)
            if (
                not os.environ.get("GHRAH_REQUIRE_BUBBLEWRAP")
                and preview["decision"] == "deny"
                and preview["reason"]["code"] == "SANDBOX_UNAVAILABLE"
            ):
                pytest.skip("Bubblewrap 不可用")
            assert preview["decision"] == "allow" and preview["write_roots"] == []
            assert preview["cwd"] == str(cwd)
            assert (await adapter.preview(run, str(private)))["decision"] == "deny"
            readonly = await execute(
                f"cat input && ! cat {shlex.quote(str(private / 'secret'))} && ! cat link "
                "&& ! touch out/forbidden && ! sh -c 'touch blocked' && touch /tmp/sandbox"
            )
            if (
                not os.environ.get("GHRAH_REQUIRE_BUBBLEWRAP")
                and readonly["receipt"]["outcome"] == "sandbox_failed"
            ):
                message = readonly["stderr"]
                if any(
                    reason in message
                    for reason in (
                        "NETLINK_ROUTE",
                        "No permissions to create a new namespace",
                        "Creating new namespace failed: Operation not permitted",
                    )
                ):
                    pytest.skip(message)

            assert readonly["exit_code"] == 0 and readonly["stdout"] == "visible", readonly
            actual = readonly["receipt"]["actual"]
            assert readonly["receipt"]["started"] and readonly["receipt"]["outcome"] == "completed"
            assert readonly["receipt"]["call_id"] == approval_request[-1]["call_id"]
            assert actual["read_roots"] == preview["read_roots"]
            assert actual["write_roots"] == []
            assert not (cwd / "blocked").exists() and not (output / "forbidden").exists()
            assert (await execute("test ! -e /tmp/sandbox"))["exit_code"] == 0

            updated = await configure([output], preview["revision"])
            writable = await adapter.preview(run, "out")
            assert writable["write_roots"] == [str(output)]
            ok = await execute(
                "printf yes > result; ! touch ../outside; ! touch ../../root", working_dir="out"
            )
            assert ok["receipt"]["actual"]["cwd"] == str(output)
            assert ok["receipt"]["actual"]["write_roots"] == [str(output)]
            assert ok["receipt"]["revision"] == updated["revision"]
            assert (output / "result").read_text() == "yes"
            assert not (cwd / "outside").exists() and not (source / "root").exists()

            command = "printf yes > durable"
            identity = {"instance_id": run.instance_id, "working_dir": "out"}
            durable = await call_provider(
                host,
                path,
                "workspace_permission_preview",
                {**identity, "command": command},
                timeout_ms=3000,
            )
            for actual, expires_at, code in (
                ("printf no > durable", int(time()) + 60, "WORKSPACE_PLAN_CHANGED"),
                (command, 1, "APPROVAL_EXPIRED"),
            ):
                with pytest.raises(CoreError) as rejected:
                    await call_provider(
                        host,
                        path + "/shell",
                        "workspace_shell_execute",
                        {
                            **identity,
                            "call_id": uuid4().hex,
                            "plan_id": durable["plan_id"],
                            "command": actual,
                            "expires_at": expires_at,
                        },
                        timeout_ms=3000,
                        effectful=True,
                    )
                assert rejected.value.code == code
            assert not (output / "durable").exists()
            failed = await execute("exit 7")
            assert failed["exit_code"] == 7 and failed["receipt"]["outcome"] == "command_failed"
            timed = await execute("sleep 30 & wait")
            assert timed["timed_out"] and timed["receipt"]["outcome"] == "timed_out", timed
            assert timed["receipt"]["actual"]["write_roots"] == [str(output)]

            change_on_approval = updated["revision"]
            stale = await execute("touch out/unapproved")
            change_on_approval = None
            assert stale["receipt"]["reason"]["code"] == "WORKSPACE_SCOPE_CHANGED"
            assert stale["receipt"]["actual"] is None and not (output / "unapproved").exists()

            nested = source / "foreign-private"
            nested.mkdir()
            await mount(foreign, nested, 1)
            denied = await execute("cat input")
            assert not denied["receipt"]["started"] and denied["receipt"]["actual"] is None
            assert denied["receipt"]["reason"]["code"] == "ACCESS_DENIED"

            current = await invoke(path, "workspace_agent_get", {})
            changed = await configure([], current["revision"], second["workspace_id"])
            assert changed["current"] == str(cwd) and changed["next_start"] == str(alternate)
            await adapter.stop(run)
            core.agents.detach_run(run)
            new = core.agents.attach_run(agent, uuid4().hex)
            assert (await adapter.start(primary, new))["current"] == str(alternate)
            await adapter.stop(new)
        await manager.shutdown()
        await admin.shutdown()
    finally:
        await kernel.aclose()
        await asyncio.gather(*(client.aclose() for client in clients))
