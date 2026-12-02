from dataclasses import asdict

import pytest
from ghrah_agent_runtime.ability_api import AbilityApi
from ghrah_core import open_core
from ghrah_core.ability.builtin.core_tools import core_tools
from ghrah_core.ability.package.library import AbilityLibrary
from ghrah_core.ability_records import ToolRef
from ghrah_core.agent_directory import AgentTemplate
from ghrah_core.errors import CoreError


async def test_management_grants_change_the_real_runtime_tools(tmp_path):
    database = tmp_path / "core.sqlite3"
    ref = ToolRef("ghrah.core", "0.1.0", "session_info")
    with open_core(database, templates=(AgentTemplate("local"),)) as core:
        library = AbilityLibrary(core, None, core_tools)
        try:
            agent = core.agents.create("甲", "local")
            run = core.agents.attach_run(agent.agent_id, "run-1")
            api = AbilityApi(core, library)
            first_page = api.invoke("catalog_list", {}).value
            assert any(member["kind"] == "skill" for member in first_page["items"])
            tail = api.invoke("catalog_list", {"cursor": first_page["next_cursor"]}).value
            assert tail == {"items": [], "next_cursor": None}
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
            assert result["agent"] == {"name": "甲", "session_id": None}
            assert api.invoke("ability_revoke", target).reported_effect == "EFFECT_OCCURRED"
            assert api.invoke("ability_revoke", target).reported_effect == "NO_EFFECT"
            with pytest.raises(CoreError, match="工具绑定已失效"):
                await core.abilities.execute(run, tool, {})
        finally:
            library.close()
