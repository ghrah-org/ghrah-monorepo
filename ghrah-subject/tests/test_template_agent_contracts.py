"""用受管句柄对照模板和项目 Agent 创建的公开调用。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fixture_manifest import load_manifest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_service_manager.agent_control import configure
from project_execution_fixture import model_edition
from test_project_provider import BASE, TEMPLATES, _running_provider

READS = (
    "template_list",
    "template_get",
    "template_revisions",
    "template_members",
    "template_endpoints",
    "template_member_options",
)
ACTIONS = (*READS, "template_create", "template_update", "template_archive")
CREATE = "project_agent_create"
BROWSER = BASE + "/browser"


async def _reject(client: KernelClient, handle: str, action: str, body: dict, code: str) -> None:
    with pytest.raises(RemoteError) as error:
        await client.call(handle, action, body)
    assert error.value.code == code, (action, error.value)
    if error.value.receipt is not None:
        assert error.value.receipt.effect_evidence == "PROVIDER_REPORTED_NO_EFFECT"


@pytest.mark.parametrize("reverse", [False, True], ids=["resource-first", "browser-first"])
async def test_template_and_agent_resource_contracts(tmp_path: Path, reverse: bool) -> None:
    """双入口重放同一份写入，逐动作核实操作许可、错误和只读结果。"""
    manifest = model_edition(tmp_path, 1)
    # 创建不应启动 Agent。只注入管理通道配置，不开进程控制监听。
    distribution, _ = configure(load_manifest(manifest), tmp_path / "agents.sock")
    async with _running_provider(distribution) as (_, client, denied):
        root = await client.open(TEMPLATES, actions=list(ACTIONS))
        browser = await client.open(BROWSER, actions=[*ACTIONS, CREATE, "project_create"])
        writer, other = (browser, root) if reverse else (root, browser)
        for path, actions in [(TEMPLATES, ACTIONS), (BROWSER, (*ACTIONS, CREATE))]:
            for action in actions:
                with pytest.raises(RemoteError) as error:
                    await denied.open(path, actions=[action])
                assert error.value.code == "ACCESS_DENIED"
        for handle in (root, browser):
            for action in ACTIONS:
                await _reject(client, handle, action, {"principal": "other"}, "INVALID_ARGUMENT")
        config = {
            "metadata": {"namespace": "demo", "name": "writer"},
            "prompt": {"system_prompt": "保持原文"},
        }
        create = {"request_id": "create", "config": config}
        first = await client.call(writer, "template_create", create)
        assert first["revision"] == 1
        ref = {"template_id": first["template_id"]}
        update = {**ref, "expected_revision": 1, "config": {"title": "更新"}}
        second = await client.call(other, "template_update", update)
        assert second["revision"] == 2 and second["metadata"]["title"] == "更新"
        assert await client.call(other, "template_create", create) == first
        await _reject(client, writer, "template_update", update, "REVISION_CONFLICT")
        for action in READS:
            body = (
                ref if action in {"template_get", "template_members", "template_revisions"} else {}
            )
            result = await client.call(root, action, body)
            assert await client.call(browser, action, body) == result
            assert await client.call(root, action, body) == result
            if action == "template_get":
                assert result == second
            elif action == "template_members":
                assert result == {**ref, "is_latest": True, "revision": 2, "available_members": []}
            elif action == "template_endpoints":
                assert "fixture-model" in result["items"]
            elif action == "template_member_options":
                assert result["format"] == "ghrah.agent-template-member-options.v1"
                assert result["items"]
            else:
                assert [row["revision"] for row in result["items"]] == (
                    [2, 1] if action == "template_revisions" else [2]
                )
                assert result["next_cursor"] is None
                metadata = {
                    key: second["metadata"][key]
                    for key in ("namespace", "name", "title", "tags", "deprecated")
                }
                expected = {
                    key: second[key]
                    for key in (
                        "template_id",
                        "revision",
                        "format",
                        "is_latest",
                        "reference_count",
                        "created_at",
                        "updated_at",
                        "archived_at",
                    )
                }
                assert result["items"][0] == {**expected, "metadata": metadata}

        project = await client.call(browser, "project_create", {"name": "项目", "request_id": "p"})
        pid = project["project_id"]
        collection = f"{BASE}/projects/{pid}/agents"
        with pytest.raises(RemoteError) as refused:
            await denied.open(collection, actions=[CREATE])
        assert refused.value.code == "ACCESS_DENIED"
        scoped = await client.open(collection, actions=[CREATE])
        agent = {**ref, "template_revision": 1, "name": "作者", "request_id": "a", "abilities": []}
        full = {**agent, "project_id": pid}
        await _reject(client, scoped, CREATE, {**agent, "project_id": "0" * 32}, "INVALID_ARGUMENT")
        await _reject(client, browser, CREATE, {**full, "principal": "forged"}, "INVALID_ARGUMENT")
        initial, replay = (scoped, agent), (browser, full)
        if reverse:
            initial, replay = replay, initial
        created = await client.call(initial[0], CREATE, initial[1])
        assert created["project_id"] == pid and created["template_revision"] == 1
        assert await client.call(replay[0], CREATE, replay[1]) == created
        for handle in (root, browser):
            history = await client.call(handle, "template_revisions", ref)
            assert [r["reference_count"] for r in history["items"]] == [0, 1]
            assert await client.call(handle, "template_create", create) == first
            await _reject(
                client,
                handle,
                "template_create",
                {**create, "config": {**config, "model": {}}},
                "IDEMPOTENCY_CONFLICT",
            )
        await _reject(client, browser, CREATE, {**full, "name": "另一个"}, "IDEMPOTENCY_CONFLICT")
        archive = {**ref, "expected_revision": 2}
        archived = await client.call(writer, "template_archive", archive)
        assert archived["archived_at"] and archived["revision"] == 2
        assert await client.call(other, "template_archive", archive) == archived
        assert await client.call(other, "template_create", create) == first
        await _reject(
            client, other, "template_archive", {**ref, "expected_revision": 1}, "REVISION_CONFLICT"
        )
        await _reject(client, scoped, CREATE, {**agent, "request_id": "other"}, "TEMPLATE_ARCHIVED")


async def test_managed_recovery_after_rollback_revocation_and_restart(tmp_path: Path) -> None:
    """受管服务真正关库重启。恢复时撤掉创建权限，只凭原主体查证补登记。"""
    path = model_edition(tmp_path, 1)
    source = path.read_text()

    def edition(manifest):
        path.write_text(manifest)
        return configure(load_manifest(path), tmp_path / "agents.sock")[0]

    project_db = tmp_path / "subject/project.sqlite3"
    core_db = tmp_path / "core/core.sqlite3"
    lookup = "agent_creation_get"
    target = "/scheme/agent/default"

    def counts():
        with closing(sqlite3.connect(project_db)) as db, closing(sqlite3.connect(core_db)) as core:
            return (
                db.execute("SELECT count(*) FROM agent_creations").fetchone()[0],
                core.execute("SELECT count(*) FROM agent_creations").fetchone()[0],
                db.execute("SELECT count(*) FROM project_agents").fetchone()[0],
            )

    async with _running_provider(edition(source)) as (_, client, subject):
        with pytest.raises(RemoteError) as denied:
            await client.open(target, actions=[lookup])
        assert denied.value.code == "ACCESS_DENIED"
        reader = await subject.open(target, actions=[lookup])
        await _reject(
            subject,
            reader,
            lookup,
            {"request_id": "test", "principal": "forged"},
            "INVALID_ARGUMENT",
        )
        browser = await client.open(BROWSER, actions=["project_create", "template_create", CREATE])
        project = await client.call(browser, "project_create", {"name": "项目", "request_id": "p"})
        template = await client.call(
            browser,
            "template_create",
            {
                "request_id": "t",
                "config": {
                    "metadata": {"namespace": "test", "name": "writer"},
                    "model": {"model_overrides": {"temperature": 0.28, "max_tokens": 32}},
                },
            },
        )
        request = dict(
            project_id=project["project_id"],
            template_id=template["template_id"],
            template_revision=1,
            request_id="client",
            name="writer",
        )
        with closing(sqlite3.connect(project_db)) as db:
            db.execute("""CREATE TRIGGER interrupt BEFORE UPDATE OF agent_id ON agent_creations
                BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        with pytest.raises(RemoteError) as failed:
            await client.call(browser, CREATE, request)
        assert failed.value.code == "CREATION_PENDING"
        assert failed.value.receipt.effect_evidence == "PROVIDER_REPORTED_EFFECT"
        assert counts() == (1, 1, 0)
        with closing(sqlite3.connect(project_db)) as db:
            key, payload = db.execute(
                "SELECT core_request_id,payload FROM agent_creations"
            ).fetchone()
            assert json.loads(payload)["model_options"] == {
                "temperature": 0.28,
                "max_output_tokens": 32,
            }
        assert key != request["request_id"]
        invocation = await subject.invoke(reader, lookup, {"request_id": key})
        result = await subject.wait(invocation)
        await subject.close(invocation)
        assert result.effect_evidence == "PROVIDER_REPORTED_NO_EFFECT"
        agent = result.value["agent_id"]
        assert result.value == dict(
            request_id=key, state="committed", agent_id=agent, retirement_state="live"
        )

    with closing(sqlite3.connect(project_db)) as db:
        db.execute("DROP TRIGGER interrupt")
    async with _running_provider(edition(source.replace('"agent_creation_get", ', ""))) as (
        _,
        client,
        subject,
    ):
        with pytest.raises(RemoteError) as revoked:
            await subject.open(target, actions=[lookup])
        assert revoked.value.code == "ACCESS_DENIED"
        browser = await client.open(BROWSER, actions=[CREATE, "project_archive"])
        await _reject(client, browser, CREATE, request, "CREATION_PENDING")
        assert counts() == (1, 1, 0)
        await client.call(
            browser, "project_archive", dict(project_id=project["project_id"], expected_revision=0)
        )

    # 暂停受理和派发，保留原查证许可。新版载荷必须仍能按原键完成登记。
    paused = source.replace('"agent_create", ', "").replace(
        "[settings.subject]", "[settings.subject]\nagent_creation_paused = true"
    )
    async with _running_provider(edition(paused)) as (_, client, subject):
        for resource in (BROWSER, BASE + "/projects/" + project["project_id"] + "/agents"):
            handle = await client.open(resource, actions=[CREATE])
            await _reject(
                client, handle, CREATE, {**request, "request_id": "new"}, "CREATION_PAUSED"
            )
        with pytest.raises(RemoteError):
            await subject.open(target, actions=["agent_create"])
        async with asyncio.timeout(12):
            while counts() != (1, 1, 1):
                await asyncio.sleep(0.1)
        with closing(sqlite3.connect(project_db)) as db:
            assert db.execute(
                "SELECT core_request_id,payload,agent_id FROM agent_creations"
            ).fetchall() == [(key, payload, agent)]
        assert (await client.call(handle, CREATE, request))["agent_id"] == agent
    async with _running_provider(edition(source)) as (_, client, _):
        browser = await client.open(BROWSER, actions=[CREATE])
        invocation = await client.invoke(browser, CREATE, request)
        result = await client.wait(invocation)
        await client.close(invocation)
        assert result.effect_evidence == "PROVIDER_REPORTED_NO_EFFECT"
        assert result.value["agent_id"] == agent and not result.value["archived"]
        assert counts() == (1, 1, 1)


async def test_legacy_core_manual_retry_preserves_id_and_respects_archive(tmp_path: Path) -> None:
    """旧发行版无查证入口时，只能由用户明确重试，归档后不再创建。"""
    path = model_edition(tmp_path, 1)
    path.write_text(
        path.read_text()
        .replace("agent_creation_recovery = true\n", "")
        .replace('"agent_creation_get", ', "")
    )
    edition, _ = configure(load_manifest(path), tmp_path / "agents.sock")
    async with _running_provider(edition) as (_, client, subject):
        with pytest.raises(RemoteError):
            await subject.open("/scheme/agent/default", actions=["agent_creation_get"])
        browser = await client.open(
            BROWSER, actions=["project_create", "template_create", CREATE, "project_archive"]
        )
        pid = (await client.call(browser, "project_create", {"name": "项目", "request_id": "p"}))[
            "project_id"
        ]
        tid = (
            await client.call(
                browser,
                "template_create",
                {
                    "request_id": "t",
                    "config": {"metadata": {"namespace": "demo", "name": "writer"}},
                },
            )
        )["template_id"]
        request = dict(
            project_id=pid, template_id=tid, template_revision=1, request_id="retry", name="助手"
        )
        with (
            closing(sqlite3.connect(tmp_path / "subject/project.sqlite3")) as db,
            closing(sqlite3.connect(tmp_path / "core/core.sqlite3")) as core,
        ):
            db.execute("""CREATE TRIGGER interrupt BEFORE UPDATE OF agent_id ON agent_creations
                BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
            for key in ("retry", "blocked"):
                with pytest.raises(RemoteError) as failure:
                    await client.call(browser, CREATE, {**request, "request_id": key})
                assert failure.value.code == "CREATION_PENDING"
            db.execute("DROP TRIGGER interrupt")
            frozen = dict(db.execute("SELECT request_id,core_request_id FROM agent_creations"))
            receipts = dict(core.execute("SELECT request_id,agent_id FROM agent_creations"))
            assert len(receipts) == len(frozen) == 2
            result = await client.call(browser, CREATE, request)
            assert result["agent_id"] == receipts[frozen["retry"]]
            await client.call(browser, "project_archive", dict(project_id=pid, expected_revision=0))
            await _reject(
                client, browser, CREATE, {**request, "request_id": "blocked"}, "CREATION_PENDING"
            )
            assert db.execute("SELECT agent_id FROM project_agents").fetchall() == [
                (result["agent_id"],)
            ]
            assert dict(core.execute("SELECT request_id,agent_id FROM agent_creations")) == receipts
