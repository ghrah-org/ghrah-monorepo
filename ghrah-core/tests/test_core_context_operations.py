import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.directory import AgentTemplate, ProjectAgentSource
from ghrah.communication.records import BranchTarget
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.project_runtime.project_agents import ProjectAgents
from ghrah_core.project_runtime.room_messages import RoomMessages


def _send(core, run, branch_id, request_id, text):
    return core.messages.accept_external(
        "viewer",
        BranchTarget(run.agent_id, branch_id),
        Submission(request_id, text),
    )


def _history(core, run, branch_id, count=6):
    for index in range(count):
        _send(core, run, branch_id, f"history-{index}", f"第{index}条原始消息" * 12)
        core.messages.complete(core.messages.claim(run), f"第{index}条原始回复" * 12)


def test_create_branch_reuses_init_and_pins_current_agent_defaults(tmp_path):
    database = tmp_path / "core.sqlite3"
    with open_core(database, templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("协作者", "worker").agent_id
        default, created = core.contexts.ensure_default_branch(agent)
        assert created
        assert core.contexts.ensure_default_branch(agent) == (default, False)

        first, created = core.contexts.create_branch(agent, "分支一", "first")
        assert created
        core.agents.update_config(
            agent, expected_revision=0, model_endpoint="next", system_prompt="新的默认配置"
        )
        second, created = core.contexts.create_branch(agent, "分支二", "second")
        assert created
        assert first["branch_id"] != second["branch_id"]
        assert first["base_node_id"] == second["base_node_id"] == default.head_node_id
        for branch, endpoint in ((first, None), (second, "next")):
            nodes = core.action_chains.history(agent, branch["branch_id"])
            assert [node.kind for node in nodes] == ["configuration_changed", "root"]
            assert nodes[0].parent_node_id == default.head_node_id
            config = core.contexts.configuration(agent, branch["branch_id"])
            assert config["configuration"]["model_endpoint"] == endpoint
        assert core.contexts.create_branch(agent, "分支一", "first") == (first, False)
        with pytest.raises(CoreError) as conflict:
            core.contexts.create_branch(agent, "分支二", "first")
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        with pytest.raises(CoreError) as duplicate:
            core.contexts.create_branch(agent, "分支一", "new-request")
        assert duplicate.value.code == "BRANCH_NAME_CONFLICT"

    with open_core(database) as core:
        assert core.contexts.create_branch(agent, "分支二", "second") == (second, False)
        assert core.contexts.ensure_default_branch(agent) == (default, False)


def test_room_core_actions_use_branch_address_and_current_head(tmp_path):
    with open_core(tmp_path / "core.sqlite3") as core:
        project_id, room_id, other_room_id = "a" * 32, "b" * 32, "c" * 32
        agent_id, _ = core.agents.create_project_agent(
            ProjectAgentSource(project_id, "1" * 32, "fingerprint", 1, 1, 0),
            AgentTemplate("template"),
            tuple,
        )
        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        room_api = RoomMessages(core)
        scope = {"project_id": project_id, "agent_id": agent_id, "room_id": room_id}
        with pytest.raises(CoreError) as invalid_room:
            api.invoke("project_agent_branch_default", {**scope, "room_id": "unrecognized-room"})
        assert invalid_room.value.code == "INVALID_ARGUMENT"
        assert len(core.action_chains.branches(agent_id)) == 1
        default = api.invoke("project_agent_branch_default", scope)
        assert default.reported_effect == "EFFECT_OCCURRED"
        assert "session_id" not in default.value
        assert (
            api.invoke("project_agent_branch_default", scope).value["branch_id"]
            == (default.value["branch_id"])
        )
        assert api.invoke("project_agent_branch_default", scope).reported_effect == "NO_EFFECT"
        other = api.invoke("project_agent_branch_default", {**scope, "room_id": other_room_id})
        standalone = api.invoke(
            "project_agent_branch_default", {"project_id": project_id, "agent_id": agent_id}
        )
        init = default.value["init_node_id"]
        assert other.value["init_node_id"] == standalone.value["init_node_id"] == init
        assert len({value.value["head_node_id"] for value in (default, other, standalone)}) == 3

        create = {**scope, "name": "Room 新分支", "request_id": "create"}
        branch = api.invoke("project_agent_branch_create", create).value
        assert branch["base_node_id"] == standalone.value["head_node_id"]
        assert api.invoke("project_agent_branch_create", create).reported_effect == "NO_EFFECT"
        assert branch["room_id"] == room_id and "session_id" not in branch
        target = {**scope, "branch_id": branch["branch_id"]}
        original_head = branch["head_node_id"]
        assert room_api.check_branch(**target).value["head_node_id"] == original_head
        config = api.invoke("project_agent_branch_configuration", target).value
        assert config["head_node_id"] == original_head
        directory = api.invoke("project_agent_branch_directory", scope).value
        assert directory["init_node_id"] == branch["init_node_id"] == init
        listing = directory["items"]
        assert {row["branch_id"] for row in listing} == {
            default.value["branch_id"],
            branch["branch_id"],
        }
        assert all("session_id" not in row for row in listing)

        page = api.invoke("project_agent_chain_history", {**target, "limit": 2}).value
        configuration, isolated_root = page["items"]
        assert configuration["parent_node_id"] == isolated_root["node_id"]
        assert isolated_root["parent_node_id"] == init
        start = api.invoke("project_agent_chain_history", {**target, "before": page["next_cursor"]})
        (logical_root,) = start.value["items"]
        assert logical_root["node_id"] == init and logical_root["parent_node_id"] is None
        assert logical_root["branch_id"] is None and start.value["next_cursor"] is None
        empty = api.invoke("project_agent_chain_history", {**target, "before": "00"})
        assert empty.value["items"] == []
        other_root = api.invoke(
            "project_agent_chain_node",
            {
                **scope,
                "room_id": other_room_id,
                "branch_id": other.value["branch_id"],
                "node_id": init,
            },
        )
        assert other_root.value["node_id"] == init
        with pytest.raises(CoreError) as hidden_root:
            api.invoke(
                "project_agent_chain_node",
                {**target, "node_id": other.value["head_node_id"]},
            )
        assert hidden_root.value.code == "NODE_NOT_FOUND"

        fork = api.invoke(
            "project_agent_chain_fork",
            {**target, "node_id": init, "request_id": "from-init", "name": "从共享起点创建"},
        )
        assert fork.value["init_node_id"] == init
        assert fork.value["base_node_id"] == isolated_root["node_id"]

        request = {**target, "allow_new": True, "text": "第一轮", "client_request_id": "first-turn"}
        first = room_api.append(**request).value["deliveries"][0]
        second = room_api.append(
            **{**request, "text": "第二轮", "client_request_id": "second-turn"}
        ).value["deliveries"][0]
        assert first["branch_id"] == second["branch_id"] == branch["branch_id"]
        assert "session_id" not in first
        assert room_api.append(**{**request, "branch_id": default.value["branch_id"]}).value[
            "deliveries"
        ] == [first]
        with pytest.raises(CoreError) as invalid:
            room_api.append(
                **{**request, "room_id": other_room_id, "client_request_id": "out-of-room"}
            )
        assert invalid.value.code == "BRANCH_NOT_FOUND"

        run = core.agents.attach_run(agent_id, "room-run")
        claim = core.messages.claim(run)
        assert claim.turn.turn_id == first["turn_id"]
        assert core.messages.context(claim) == ()
        core.messages.complete(claim, "第一轮回复")
        head = room_api.check_branch(**target).value["head_node_id"]

        claim = core.messages.claim(run)
        assert claim.turn.turn_id == second["turn_id"]
        assert [entry.text for entry in core.messages.context(claim)] == ["第一轮", "第一轮回复"]
        top = api.invoke("project_agent_chain_history", target).value["items"][0]
        assert top["kind"] == "turn_started" and top["parent_node_id"] == head
        assert "session_id" not in top
        detail = api.invoke("project_agent_chain_node", {**target, "node_id": top["node_id"]}).value
        assert detail["node_id"] == top["node_id"] and "session_id" not in detail
        with pytest.raises(CoreError) as hidden:
            api.invoke("project_agent_chain_history", {**target, "room_id": other_room_id})
        assert hidden.value.code == "BRANCH_NOT_FOUND"

        core.messages.complete(claim, "第二轮回复")
        transcript = api.invoke("project_agent_branch_transcript", target).value["turns"]
        assert [item["text"] for item in transcript] == ["第一轮", "第二轮"]
        assert all("session_id" not in item for item in transcript)


def test_create_context_and_fork_with_inherited_history(tmp_path):
    with open_core(tmp_path / "core.db", templates=(AgentTemplate("worker"),)) as core:
        agent = core.agents.create("协作者", "worker").agent_id
        other = core.agents.create("另一 Agent", "worker").agent_id
        run = core.agents.attach_run(agent, "instance")
        result, changed = core.contexts.create_branch(agent, "新上下文", "create")
        new = result["branch_id"]
        assert changed and result["base_node_id"] != result["head_node_id"]
        assert core.contexts.create_branch(agent, "新上下文", "create") == (result, False)
        with pytest.raises(CoreError, match="请求标识"):
            core.contexts.create_branch(agent, "其他上下文", "create")
        root = core.action_chains.node(agent, result["base_node_id"])
        assert root.kind == "root"
        _history(core, run, new, 2)
        previous = core.action_chains.history(agent, new)
        selected = previous[2]
        args = (agent, new, selected.node_id, "回看", "fork")
        fork, changed = core.contexts.fork(*args)
        assert changed and fork["head_node_id"] == selected.node_id
        assert core.contexts.fork(*args) == (fork, False)
        with pytest.raises(CoreError, match="同名分支"):
            core.contexts.fork(*args[:-1], "duplicate-name")
        first = core.action_chains.history(agent, fork["branch_id"], limit=1)
        older = core.action_chains.history(agent, fork["branch_id"], before=selected.sequence)
        assert first + older == previous[2:]
        assert core.action_chains.history(agent, new) == previous
        with pytest.raises(CoreError, match="节点不属于"):
            core.contexts.fork(agent, fork["branch_id"], previous[0].node_id, "错分支", "wrong")
        with pytest.raises(CoreError, match="分支不存在"):
            core.contexts.fork(other, new, root.node_id, "错归属", "foreign")
        with pytest.raises(CoreError, match="保留前缀"):
            core.contexts.create_branch(agent, "room/reserved", "reserved")
