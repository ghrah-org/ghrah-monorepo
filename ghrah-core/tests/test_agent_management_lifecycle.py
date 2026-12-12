from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentRun
from ghrah.agents.execution_policy import SlotLimits
from ghrah.agents.management import AgentManagement
from ghrah.agents.scheduler import RunExecution
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.project_runtime.project_agents import ProjectAgents
from ghrah_core.project_runtime.room_messages import RoomMessages


def test_generic_creation_is_atomic_and_independent_of_project_sources(tmp_path):
    request = {
        "name": "普通",
        "request_id": "1" * 32,
        "abilities": [
            {
                "package": "ghrah.core",
                "member": "branch_info",
                "version": "0.1.0",
                "kind": "operation",
                "default_binding": "info",
            }
        ],
    }
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        projects = ProjectAgents(core, library)
        project_agent = projects.create(
            project_id="2" * 32,
            template_id="3" * 32,
            template_revision=1,
            request_id=request["request_id"],
            system_prompt="",
            model_endpoint=None,
            max_iterations=1,
            communication_timeout=3,
            abilities=[],
        ).value["agent_id"]
        with pytest.raises(CoreError, match="没有可管理"):
            core.agents.require_owner("host", project_agent)
        invalid = dict(request, abilities=[request["abilities"][0] | {"member": "not_found"}])
        with pytest.raises(CoreError, match="失效"):
            management.create("host", **invalid)
        assert len(core.agents.list()) == 1
        receipt, created = management.create("host", **request)
        agent = receipt["agent_id"]
        assert created and agent != project_agent
        target = {"agent_id": agent}
        with pytest.raises(CoreError, match="不属于受管"):
            projects.invoke("project_agent_branch_default", target)
        with pytest.raises(CoreError, match="此 Agent"):
            RoomMessages(core).invoke(
                "room_message_append",
                dict(
                    **target,
                    project_id="2" * 32,
                    room_id="4" * 32,
                    client_request_id="new",
                    branch_id=core.messages.default_target(agent).branch_id,
                    allow_new=True,
                    text="禁止跨域",
                ),
            )
        core.abilities.revoke(agent, ToolRef("ghrah.core", "0.1.0", "branch_info"))
        # 普通 Agent 的配置、幂等回执、分支与退役不再查询项目表。
        core.agents._db.execute("DROP TABLE project_agent_sources")
        assert management.create("host", **request) == (receipt, False)
        assert not core.abilities.granted_members(agent)
        assert not core.abilities.binding_snapshot(agent)["bindings"]
        core.agents.update_config(
            agent, expected_revision=0, model_endpoint=None, system_prompt="新值"
        )
        branch, _ = core.contexts.create_branch(agent, "新分支", "fork")
        assert (
            core.contexts.configuration_snapshot(agent, branch["branch_id"])["configuration"][
                "system_prompt"
            ]
            == "新值"
        )
        assert core.agents.retire(agent, finish=False)
        assert core.agents.retire(agent, finish=True)


def test_failed_scheduler_start_leaves_no_active_instance(tmp_path):
    class FailingScheduler:
        limits = SlotLimits()

        def start(self, run, execution):
            raise RuntimeError("启动失败")

    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library, FailingScheduler())
        receipt, _ = management.create("host", request_id="request", name="普通")
        run = AgentRun(receipt["agent_id"], "instance")
        with pytest.raises(RuntimeError, match="启动失败"):
            management.start(run, 0, RunExecution(core, None))
        assert management.status(run.agent_id)[0]["instance_id"] is None
        with pytest.raises(CoreError, match="标识已使用"):
            management.start(run, 0, RunExecution(core, None))
