"""通过真实 Kernel、Core、Subject 和 Room 验证多宿主增减与重启。"""

import asyncio
import json
import os
import shutil
from dataclasses import asdict
from pathlib import Path

from aiohttp import web
from ghrah_subject.linux_sandbox import backend_available
from ghrah_subject.workspace_ability import READS, SHELL
from project_execution_fixture import ROOT, model_edition
from subject_notes_fixture import FIRST, SECOND
from test_project_execution import _create_agent, _edition, _wait_delivery, _wait_state
from test_project_managed_tools import _function, _reply

_AGENT = "project/project-agent-"
_READ = next(ref for ref in READS if ref.member == "read_file")


def _install(tmp_path, manifest, monkeypatch):
    component = ROOT / "ghrah-subject/component.toml"
    fixture = tmp_path / "component.toml"
    fixture.write_text(
        component.read_text().replace(
            'module = "ghrah_subject"', 'module = "subject_notes_fixture"'
        )
    )
    shutil.copy(Path(__file__).with_name("subject_notes_fixture.py"), tmp_path)
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join([str(tmp_path), *[str(path) for path in ROOT.glob("ghrah-*/src")]]),
    )
    source = component.parent / "src/ghrah_subject/ability_packages"
    packages = tmp_path / "packages"
    shutil.copytree(source, packages)
    definition = """
format: ghrah.ability-definition
schema_version: '1'
identity: {namespace: demo, name: notes, version: '0.1.0'}
title: Notes
description: Read internal notes.
members:
  operations:
"""
    for ref in (FIRST, SECOND):
        definition += """
    NAME:
      title: NAME
      description: Read NAME.
      entry: operations/NAME.py
      input_schema: {type: object, properties: {}, additionalProperties: false}
      output_schema:
        type: object
        properties: {pid: {type: integer}, member: {type: string}}
        required: [pid, member]
        additionalProperties: false
      execution: {mode: request, timeout_ms: 3000, cancellation: cooperative,
                  on_revoke: drain, retry: never}
""".replace("NAME", ref.member)
    (packages / "notes.yaml").write_text(definition)
    with (packages / "host.toml").open("a") as file:
        file.write("""
[[packages]]
package = "demo.notes"
version = "0.1.0"
definition = "notes.yaml"
readonly = ["title", "count"]
""")
    manifest.write_text(
        manifest.read_text()
        .replace(str(component), str(fixture))
        .replace(str(source), str(packages))
        .replace('["ghrah.fs", "ghrah.shell"]', '["ghrah.fs", "ghrah.shell", "demo.notes"]')
    )


async def test_subject_hosts_share_one_publisher(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note").write_text("from FS")
    database = tmp_path / "core/core.sqlite3"
    observed = {}
    calls = {}

    async def infer(request):
        body = await request.json()
        last = body["messages"][-1]
        if last["role"] == "tool":
            observed[last["tool_call_id"]] = json.loads(last["content"])
            return _reply(text="完成")
        key = last["content"]
        member, arguments = calls[key]
        return _reply(calls=[_function(key, member, json.dumps(arguments))])

    async def change(step, revision):
        (tmp_path / step).touch()
        receipt = tmp_path / f"{step}.json"
        async with asyncio.timeout(6):
            while not receipt.exists():
                await asyncio.sleep(0.02)
        assert json.loads(receipt.read_text()) == {"changed": True, "revision": revision}

    async def send(ref, args=None, *, pause=False):
        key = f"invoke-{len(calls)}"
        calls[key] = ref.member, args or {}
        receipt = await call(
            "/api/project-room/messages",
            {
                **agent,
                "room_id": room.room_id,
                "client_request_id": key,
                "text": key,
            },
        )
        turn = await _wait_delivery(database, receipt["deliveries"][0]["delivery_id"])
        if pause:
            await _wait_state(database, turn, "paused")
            transcript = await call(
                "/api/project-room/transcript",
                {"project_id": agent["project_id"], "room_id": room.room_id},
            )
            prompt = next(t for t in transcript["turns"] if t["turn_id"] == turn)["human_input"]
            assert prompt["kind"] == "workspace_shell"
            return key, turn, prompt
        await _wait_state(database, turn, "completed")
        return observed[key]

    async def read():
        result = await send(_READ, {"file_path": "note"})
        assert result["content"] == "from FS"

    async def notes(ref):
        assert await send(ref) == {"pid": ready["services"]["subject"]["pid"], "member": ref.member}

    app = web.Application()
    app.router.add_post("/v1/chat/completions", infer)
    server = web.AppRunner(app, handler_cancellation=True)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        manifest = model_edition(tmp_path, server.addresses[0][1])
        _install(tmp_path, manifest, monkeypatch)
        ready = {}
        async with _edition(manifest, {}, runtime=ready) as call:
            agent, ((room, _), _) = await _create_agent(call, workspace)
            await call(
                "project/workspace-agent-configure",
                {
                    **agent,
                    "expected_revision": 1,
                    "override": None,
                    "read_roots": [str(workspace)],
                    "write_roots": [],
                },
            )
            await call(_AGENT + "start", agent)
            await change("attach", 2)
            page = await call(_AGENT + "ability-list", agent)
            qualified = {**asdict(FIRST), "member": f"{FIRST.package}.{FIRST.member}"}
            assert all(row["ref"] != qualified for row in page["items"])
            shell = backend_available()
            refs = (_READ, FIRST, SECOND)
            for ref in refs + ((SHELL,) if shell else ()):
                payload = {**agent, "ref": asdict(ref)}
                await call(_AGENT + "ability-grant", payload)
                await call(_AGENT + "ability-bind", {**payload, "name": ref.member})
            page = await call(_AGENT + "ability-list", agent)
            entry = next(row for row in page["items"] if row["ref"] == qualified)
            assert entry["available"] and entry["allowed"] and entry["bindings"] == [FIRST.member]
            await notes(FIRST)
            await read()
            await change("expand", 3)
            await notes(SECOND)
            await change("shrink", 4)
            assert await send(FIRST) == {"error": "TOOL_UNAVAILABLE"}
            await notes(SECOND)
            if shell:
                key, turn, prompt = await send(SHELL, {"command": "pwd"}, pause=True)
            await change("withdraw", 5)
            if shell:
                await call(
                    "/api/project-room/respond",
                    {
                        **agent,
                        "room_id": room.room_id,
                        "request_id": prompt["request_id"],
                        "kind": prompt["kind"],
                        "answers": {"approve": False},
                    },
                )
                await _wait_state(database, turn, "completed")
                assert observed[key] == {"error": "APPROVAL_DENIED"}
            assert await send(SECOND) == {"error": "TOOL_UNAVAILABLE"}
            await read()

        for step in ("attach", "expand", "shrink", "withdraw"):
            (tmp_path / step).unlink()
            (tmp_path / f"{step}.json").unlink()
        async with _edition(manifest, {}, runtime=ready) as call:
            await call(_AGENT + "start", agent)
            await read()
            assert await send(FIRST) == {"error": "TOOL_UNAVAILABLE"}
            await change("attach", 2)
            await notes(FIRST)
    finally:
        await server.cleanup()
