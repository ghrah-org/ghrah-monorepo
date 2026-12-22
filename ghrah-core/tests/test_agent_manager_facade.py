"""核验 AgentManager 门面保留原 Provider 参数契约与结果信封。"""

from inspect import signature

import pytest
from ghrah.ability_management.ability_api import AbilityApi
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.agent_manager import AgentManager
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.manager_contract import (
    ABILITY_LIST,
    ABILITY_WRITES,
    BRANCH_COMPACT,
    BRANCH_COMPACTION_STATUS,
    BRANCH_CONFIGURATION,
    BRANCH_CONFIGURE,
    BRANCH_DEFAULT,
    BRANCH_UPDATE,
    CHAIN_BRANCHES,
    CHAIN_FORK,
    CHAIN_HISTORY,
    CHAIN_NODE,
    CHAIN_TOPOLOGY,
    CHAIN_TURN,
)
from ghrah.project_runtime.project_agents import ProjectAgents


def test_agent_manager_handlers_preserve_legacy_parameter_binding(tmp_path) -> None:
    """旧动作参数绑定继续由门面签名界定，项目能力写入省略 action 且结果转换为 ProviderResult。"""
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core:
        agent, _ = core.agents.create_once(
            principal=SUBJECT_PRINCIPAL,
            request_id="facade-agent",
            name="协作者",
            fingerprint="facade-agent",
            template=AgentTemplate("worker"),
        )
        library = AbilityLibrary(core, None, core_tools)
        api = ProjectAgents(core, library)
        handlers = AgentManager(core, AbilityApi(core, library), None).handlers()
        expected = {
            CHAIN_BRANCHES,
            CHAIN_HISTORY,
            CHAIN_NODE,
            CHAIN_TOPOLOGY,
            CHAIN_TURN,
            CHAIN_FORK,
            BRANCH_DEFAULT,
            BRANCH_UPDATE,
            BRANCH_CONFIGURATION,
            BRANCH_CONFIGURE,
            BRANCH_COMPACT,
            BRANCH_COMPACTION_STATUS,
            ABILITY_LIST,
            *ABILITY_WRITES,
        }
        assert set(handlers) == expected
        for action in ABILITY_WRITES:
            assert "action" not in signature(handlers[action]).parameters

        branch_id = api.invoke("project_agent_branch_default", {"agent_id": agent}).value[
            "branch_id"
        ]
        assert branch_id
        assert not any(action.startswith("project_agent_turn_") for action in handlers)
        with pytest.raises(CoreError, match="参数无效") as invalid:
            api.invoke(ABILITY_LIST, {"agent_id": agent, "action": "pause"})
        assert invalid.value.code == "INVALID_ARGUMENT"


def test_project_member_writes_do_not_dispatch_global_actions(tmp_path) -> None:
    """兼容入口只按项目动作写成员，并拒绝跨动作参数。"""
    from contextlib import closing
    from unittest.mock import patch

    from ghrah.project_runtime.manager_contract import ABILITY_UPDATE_MEMBERS

    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        agent, _ = core.agents.create_once(
            principal=SUBJECT_PRINCIPAL,
            request_id="create",
            name="助手",
            fingerprint="create",
            template=AgentTemplate("worker"),
        )
        abilities = AbilityApi(core, library)
        project = ProjectAgents(core, library, abilities=abilities)
        ref = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
        member = {"ref": ref, "visible": True, "bind": True}
        arguments = {"agent_id": agent, "members": [member]}
        with patch.object(abilities, "invoke", side_effect=AssertionError("全局动作")):
            for changed in (True, False):
                result = project.invoke(ABILITY_UPDATE_MEMBERS, arguments)
                assert result.value["changed"] is changed
                assert result.reported_effect == ("EFFECT_OCCURRED" if changed else "NO_EFFECT")
            with pytest.raises(CoreError) as denied:
                project.invoke(
                    "project_agent_ability_grant", {"agent_id": agent, "ref": ref, "bind": False}
                )
            assert denied.value.code == "INVALID_ARGUMENT"
