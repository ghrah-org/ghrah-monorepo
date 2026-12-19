"""用受管句柄对照模板和项目 Agent 创建的公开调用。"""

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
