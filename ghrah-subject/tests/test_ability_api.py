from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import pytest
from ghrah_core import open_core
from ghrah_core.ability.builtin.core_tools import core_tools
from ghrah_core.ability.package.library import AbilityLibrary
from ghrah_core.ability_management.ability_api import AbilityApi
from ghrah_core.ability_records import ToolRef
from ghrah_core.agent_directory import AgentTemplate
from ghrah_core.errors import CoreError
from ghrah_core.executor_registry import ExecutorRegistry
from ghrah_core.project_runtime.workspace_publication import workspace_definitions
from ghrah_subject import __file__ as subject_file


def test_default_binding_batch_checks_version_and_rolls_back(tmp_path):
    info = ToolRef("ghrah.core", "0.1.0", "branch_info")
    ask = ToolRef("ghrah.human_input", "0.1.0", "ask")
    with (
        open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("local"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        api = AbilityApi(core, library)
        agent = core.agents.create("甲", "local").agent_id
        core.abilities.grant(agent, info)
        first = api.binding_snapshot(agent_id=agent).value
        attempt = api.replace_bindings(
            agent_id=agent, expected_version=first["version"], bindings=[{"ref": asdict(info)}]
        )
        saved = attempt.value
        assert attempt.reported_effect == "EFFECT_OCCURRED"
        assert saved["bindings"][0]["name"] == info.member
        with pytest.raises(CoreError, match="默认绑定已变更"):
            api.replace_bindings(agent_id=agent, expected_version=first["version"], bindings=[])

        def replace(bindings):
            return api.replace_bindings(
                agent_id=agent, expected_version=saved["version"], bindings=bindings
            )

        renamed = {"ref": asdict(info), "name": "same"}
        with pytest.raises(CoreError, match="0.1.0/branch_info.*0.1.0/ask"):
            replace([renamed, {"ref": asdict(ask), "name": "same"}])
        with pytest.raises(CoreError, match="保留"):
            replace([{**renamed, "name": "execute_tool"}])
        with pytest.raises(CoreError, match="尚未获授"):
            replace([renamed, {"ref": asdict(ask)}])
        assert api.binding_snapshot(agent_id=agent).value == saved
        core.abilities.grant(agent, ask)
        updated = replace([{"ref": asdict(info)}, {"ref": asdict(ask)}]).value
        assert {item["name"]: item for item in updated["bindings"]}["branch_info"] == saved[
            "bindings"
        ][0]


def test_template_catalog_provides_explicit_conversation_and_end_task(tmp_path):
    # 先用已发布的成员组合创建旧目录，再验证发行版可在同一数据库上登记两个版本。
    definitions = workspace_definitions("subject", Path(subject_file).parent / "ability_packages")
    old = dict(definitions["subject"])
    old["packages"] = [p for p in old["packages"] if p["version"] == "0.1.0"]
    legacy_fs = next(p for p in old["packages"] if p["package"] == "ghrah.fs")
    assert legacy_fs["digest"] == (
        "sha256:57beea2683d7bc25ca0ced88205ad66a4479bfacf172f20120668e72282321ba"
    )
    assert legacy_fs["readonly"] == ["list_directory", "read_file", "search_files"]
    assert legacy_fs["approvals"] == {"write_file": "workspace_write"}
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("local"),)) as core:
        ExecutorRegistry(None, core.abilities.component_tools, {"subject": old})
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("local"),)) as core:
        ExecutorRegistry(
            None,
            core.abilities.component_tools,
            definitions,
        )
        library = AbilityLibrary(core, None, core_tools)
        try:
            api = AbilityApi(core, library)
            members = {}
            cursor = None
            while True:
                page = api.invoke("catalog_list", {"cursor": cursor}).value
                for item in page["items"]:
                    key = item["package"], item["version"], item["member"]
                    assert key not in members
                    members[key] = item
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            read = members["ghrah.fs", "0.1.0", "read_file"]
            assert ("ghrah.fs", "0.2.0", "read_file") in members
            assert ("ghrah.fs", "0.2.0", "search_files") in members
            write = members["ghrah.fs", "0.1.0", "write_file"]
            assert read["kind"] == write["kind"] == "operation"
            assert ("ghrah.fs", "0.1.0", "delete_file") not in members
            assert not read["executable"] and not write["executable"]
            assert members["ghrah.core", "0.1.0", "branch_info"]["executable"]
            discovery = members["ghrah.core", "0.2.0", "search_skills"]
            assert discovery["declarable"] and not discovery["bindable"]
            assert not members["ghrah.shell", "0.1.0", "execute_command"]["executable"]
            assert ("ghrah.cluster", "0.1.0", "spawn_agent") not in members
            agent = core.agents.create("甲", "local")
            conversation = members["ghrah.core", "0.1.0", "conversation"]
            assert conversation["requirement"] == "conversation_model"
            assert conversation["executable"] is False
            assert members["ghrah.core", "0.1.0", "end_task"]["executable"] is True
            run = core.agents.attach_run(agent.agent_id, "run-1")
            for key in ("conversation", "end_task"):
                ref = asdict(ToolRef("ghrah.core", "0.1.0", key))
                target = {"agent_id": agent.agent_id, "ref": ref}
                before = api.invoke("ability_inspect", target).value
                assert before["grantable"] and not before["allowed"] and not before["bindings"]
                receipt = api.invoke("ability_grant", target)
                assert receipt.reported_effect == "EFFECT_OCCURRED"
                assert not core.abilities.tools(run)
                if key == "conversation":
                    with pytest.raises(CoreError, match="没有可绑定的执行器"):
                        api.invoke("ability_bind", {**target, "name": key})
                else:
                    api.invoke("ability_bind", {**target, "name": key})
                    assert [tool.name for tool in core.abilities.tools(run)] == [key]
            for key in ("read_file", "write_file"):
                target = {
                    "agent_id": agent.agent_id,
                    "ref": asdict(ToolRef("ghrah.fs", "0.1.0", key)),
                }
                status = api.invoke("ability_inspect", target).value
                assert status["grantable"] and status["bindable"]
                assert status["declarable"] and not status["managed_executor_registered"]
                assert status["member_source"] == "component" and status["source"] is None
                assert api.invoke("ability_grant", target).value == {"allowed": True}
                status = api.invoke("ability_inspect", target).value
                assert status["discoverable"] and status["source"] == "admin"
                assert api.invoke("ability_bind", {**target, "name": key}).value["name"] == key
            assert [tool.name for tool in core.abilities.tools(run)] == ["end_task"]
        finally:
            library.close()


async def test_management_grants_change_the_real_runtime_tools(tmp_path):
    database = tmp_path / "core.sqlite3"
    ref = ToolRef("ghrah.core", "0.1.0", "branch_info")
    with open_core(database, templates=(AgentTemplate("local"),)) as core:
        library = AbilityLibrary(core, None, core_tools)
        try:
            agent = core.agents.create("甲", "local")
            run = core.agents.attach_run(agent.agent_id, "run-1")
            api = AbilityApi(core, library)
            first_page = api.invoke("catalog_list", {}).value
            assert any(member["kind"] == "skill" for member in first_page["items"])
            tail = api.invoke("catalog_list", {"cursor": first_page["next_cursor"]}).value
            assert ("ghrah.human_input", "ask") in {
                (item["package"], item["member"]) for item in tail["items"]
            }
            assert tail["next_cursor"] is None
            target = {"agent_id": agent.agent_id, "ref": asdict(ref)}
            assert core.abilities.tools(run) == ()
            assert api.invoke("ability_grant", target).reported_effect == "EFFECT_OCCURRED"
            assert api.invoke("ability_grant", target).reported_effect == "NO_EFFECT"
            binding = {**target, "name": "session"}
            first = api.invoke("ability_bind", binding)
            retry = api.invoke("ability_bind", binding)
            assert (first.reported_effect, retry.reported_effect) == (
                "EFFECT_OCCURRED",
                "NO_EFFECT",
            )
            assert first.value == retry.value
            (tool,) = core.abilities.tools(run)
            result = await core.abilities.execute(run, tool, {})
            assert result["agent"] == {"name": "甲", "branch_id": None}
            assert api.invoke("ability_revoke", target).reported_effect == "EFFECT_OCCURRED"
            assert api.invoke("ability_revoke", target).reported_effect == "NO_EFFECT"
            with pytest.raises(CoreError, match="工具绑定已失效"):
                await core.abilities.execute(run, tool, {})
        finally:
            library.close()
