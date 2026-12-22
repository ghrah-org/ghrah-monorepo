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
    ABILITY_UPDATE_MEMBERS,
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
    TURN_ABORT,
    TURN_PAUSE,
    TURN_RESUME,
)
from ghrah.project_runtime.project_agents import ProjectAgents


def test_agent_manager_handlers_preserve_legacy_parameter_binding(tmp_path) -> None:
    """旧动作参数绑定继续由门面签名界定，轮次暂停省略 action 且结果转换为 ProviderResult。"""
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
            TURN_PAUSE,
            TURN_RESUME,
            TURN_ABORT,
            ABILITY_LIST,
            ABILITY_UPDATE_MEMBERS,
        }
        assert set(handlers) == expected
        for action in (TURN_PAUSE, TURN_RESUME, TURN_ABORT):
            assert "action" not in signature(handlers[action]).parameters

        branch_id = api.invoke("project_agent_branch_default", {"agent_id": agent}).value[
            "branch_id"
        ]
        idle = api.invoke(TURN_PAUSE, {"agent_id": agent, "branch_id": branch_id})
        assert idle.value == {"state": "idle", "changed": False}
        assert idle.reported_effect == "NO_EFFECT"
        with pytest.raises(CoreError, match="参数无效") as invalid:
            api.invoke(TURN_PAUSE, {"agent_id": agent, "branch_id": branch_id, "action": "pause"})
        assert invalid.value.code == "INVALID_ARGUMENT"
