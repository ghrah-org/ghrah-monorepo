# SPDX-License-Identifier: Apache-2.0
"""经 Subject 管理接口验收同一运行代次的只读工具授予与撤销。"""

from __future__ import annotations

from ast import literal_eval
from typing import Any

import httpx2
import pytest
from ability_testutil import EchoLLM
from ghrah.ability.access import GrantPolicy
from ghrah.ability.access.startup import StartupGrantError, StartupGrantMaterializer
from ghrah.agents import builder
from ghrah.chat.content import TextBlock, ToolCallBlock
from ghrah.chat.format import LLMResponse
from ghrah.protocol.views.core import AgentAssemblySpec
from ouroboros import Context  # type: ignore[import-untyped]
from test_project_lifecycle_e2e import _config, _data

from ghrah.subject.runtime.ouroboros_bridge import bridge_command
from ghrah.subject.units import mount_builtin_units


class QueryModel(EchoLLM):
    """记录可见工具，并在获准后执行一次真实查询。"""

    def __init__(self) -> None:
        self.tools: set[str] = set()
        self.called = False
        self.result: dict[str, Any] | None = None

    def configure_tools(self, tools: list[dict[str, Any]]) -> None:
        self.tools = {tool["function"]["name"] for tool in tools}

    async def generate(self, messages: Any, tools: Any = None) -> LLMResponse:
        if "query_agents" not in self.tools:
            return LLMResponse(content_blocks=[TextBlock(text="unavailable")])
        if not self.called:
            self.called = True
            return LLMResponse(
                content_blocks=[
                    ToolCallBlock(id="query", name="query_agents", arguments={"filter": "target"})
                ]
            )
        for message in messages:
            for block in message.content_blocks:
                if getattr(block, "tool_call_id", None) == "query":
                    assert block.success, block
                    self.result = literal_eval(block.content)
        return LLMResponse(content_blocks=[TextBlock(text="queried")])


@pytest.mark.parametrize("permission_authority", ["legacy", "shadow", "v2"])
async def test_grant_bind_invoke_and_revoke_query_in_same_run(
    tmp_path, monkeypatch, permission_authority
) -> None:
    model = QueryModel()
    monkeypatch.setattr(builder, "_default_llm_factory", lambda _: model)
    build_query = StartupGrantMaterializer._build_online_query
    first_attempt = True

    async def build_with_one_failure(materializer, fence):
        nonlocal first_attempt
        if first_attempt:
            first_attempt = False
            raise StartupGrantError("test: runtime builder is temporarily unavailable")
        return await build_query(materializer, fence)

    monkeypatch.setattr(StartupGrantMaterializer, "_build_online_query", build_with_one_failure)
    config = _config(tmp_path)
    config.ability_grant_policy = GrantPolicy()
    config.ability.permission_authority = permission_authority

    def spec(name: str, member: str) -> AgentAssemblySpec:
        return AgentAssemblySpec.model_validate(
            {
                "name": name,
                "config": {
                    "model": {"endpoint_name": "test"},
                    "prompt": {"system_prompt": "Ability grants test"},
                    "limits": {"max_iterations": 3, "communication_timeout": 5},
                },
                "members": [{"member": "ghrah.core.conversation"}, {"member": member}],
            }
        )

    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        project = _data(await bridge_command(ctx, "project_create", {"name": "online"}))
        project_id = project["project"]["project_id"]
        registry = ctx.get("core_cluster_registry")
        handle = registry.get_handle(project_id)
        await handle.create_assembly(spec("seed", "ghrah.cluster.query_agents"))
        target = await handle.create_assembly(spec("target", "ghrah.core.session_info"))
        project_manager = ctx.get("project_manager")
        await project_manager.adopt_existing_agents(project_id)
        port = registry.port_for(project_id)
        transport = httpx2.ASGITransport(app=ctx.get("observer_endpoint").app)
        url = f"/api/v1/projects/{project_id}/agents/{target.agent_id}"

        async def talk():
            response = await port.dispatch_command(
                "send_message",
                {
                    "project_id": project_id,
                    "agent_id": target.agent_id,
                    "target": "target",
                    "content": "query",
                    "timeout": 5,
                },
            )
            return _data(response)["content"]

        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            admin_url = f"{url}/ability-admin"

            async def admin():
                response = await client.get(admin_url)
                assert response.status_code == 200, response.text
                return response.json()

            async def grant_query(revision: int) -> int:
                grant = await client.put(
                    f"{url}/ability-tree/grants/cluster",
                    json={
                        "alias": "cluster",
                        "instance_id": "ghrah-cluster",
                        "members": ["query_agents"],
                        "expected_revision": revision,
                    },
                )
                assert grant.status_code == 200, grant.text
                return grant.json()["revision"]

            async def bind_query(revision: int) -> int:
                bind = await client.put(
                    f"{url}/ability-tree/tools/query_agents",
                    json={
                        "alias": "cluster",
                        "member": "query_agents",
                        "tool_name": "query_agents",
                        "expected_revision": revision,
                    },
                )
                assert bind.status_code == 200, bind.text
                return bind.json()["revision"]

            async def revoke_query(revision: int) -> None:
                revoke = await client.delete(
                    f"{url}/ability-tree/grants/cluster",
                    params={"expected_revision": revision},
                )
                assert revoke.status_code == 200, revoke.text

            initial = await admin()
            assert await talk() == "unavailable"
            saved = await grant_query(initial["revision"])
            assert await talk() == "unavailable"
            bound = await bind_query(saved)
            assert await bind_query(bound) == bound
            pending = await admin()
            assert not pending["lifecycle"]["requires_respawn"]
            assert any("下一次迭代装配" in item for item in pending["lifecycle"]["pending_reasons"])
            assert await talk() == "unavailable"
            failed = await admin()
            assert any("在线装配失败" in item for item in failed["lifecycle"]["pending_reasons"])
            assert await talk() == "queried"
            assert model.called
            assert model.result is not None
            assert model.result["count"] == 1
            assert model.result["agents"][0]["name"] == "target"
            online = await admin()
            assert online["run_id"] == initial["run_id"] == target.incarnation_id
            assert "query_agents" in online["surface"]["current_runtime"]
            assert not online["lifecycle"]["pending_reasons"]

            await revoke_query(online["revision"])
            rejected = await port.dispatch_command(
                "execute_ability",
                {
                    "agent_name": "target",
                    "ability_name": "query_agents",
                    "request_id": "after-revoke",
                    "tool_args": {},
                },
            )
            assert not _data(rejected)["success"]
            assert await talk() == "unavailable"
            assert "query_agents" not in model.tools
            after = await admin()
            assert after["run_id"] == target.incarnation_id
            assert "query_agents" not in after["surface"]["current_runtime"]

            await grant_query(after["revision"])
            await handle.stop_assembly(target.agent_id)
            restarted = await handle.start_assembly(target.agent_id)
            assert restarted.incarnation_id != target.incarnation_id
            assert await talk() == "unavailable"
            after_restart = await admin()
            assert any(item["alias"] == "cluster" for item in after_restart["grants"])
            assert "query_agents" not in {item["name"] for item in after_restart["bound_tools"]}

            await bind_query(after_restart["revision"])
            await handle.stop_assembly(target.agent_id)
            restored = await handle.start_assembly(target.agent_id)
            assert restored.incarnation_id != restarted.incarnation_id
            assert await talk() == "queried"
            restored_admin = await admin()
            assert "query_agents" in restored_admin["surface"]["current_runtime"]

            await revoke_query(restored_admin["revision"])
            await handle.stop_assembly(target.agent_id)
            await handle.start_assembly(target.agent_id)
            assert await talk() == "unavailable"
            assert all(grant["alias"] != "cluster" for grant in (await admin())["grants"])
