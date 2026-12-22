import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.communication.records import BranchTarget
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.project_agents import ProjectAgents
from ghrah.project_runtime.room_messages import RoomMessages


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
        default = core.action_chains.default_branch(agent)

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
        assert core.action_chains.default_branch(agent) == default


def test_room_deliveries_share_agent_head_and_keep_room_receipts_separate(tmp_path):
    with open_core(tmp_path / "core.sqlite3", templates=(AgentTemplate("worker"),)) as core:
        agent, _ = core.agents.create_once(
            principal=SUBJECT_PRINCIPAL,
            request_id="first",
            name="协作者",
            fingerprint="first",
            template=AgentTemplate("worker"),
        )
        other_agent = core.agents.create("另一 Agent", "worker").agent_id
        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        portal = RoomMessages(core)
        scope = {"agent_id": agent}
        default = api.invoke("project_agent_branch_default", scope)
        assert default.reported_effect == "NO_EFFECT"
        assert len(core.action_chains.branches(agent)) == 1
        create = {**scope, "name": "新分支", "request_id": "create"}
        branch, created = core.contexts.create_branch(**create)
        assert created
        assert branch["base_node_id"] == default.value["head_node_id"]
        assert core.contexts.create_branch(**create) == (branch, False)

        target = {**scope, "branch_id": branch["branch_id"]}
        initial_head = branch["head_node_id"]
        assert portal.check_branch(**target).value["head_node_id"] == initial_head
        assert (
            api.invoke("project_agent_branch_default", target).value["head_node_id"] == initial_head
        )
        listing = api.invoke("project_agent_branch_directory", scope).value
        assert listing["init_node_id"] == default.value["init_node_id"]
        assert {item["branch_id"] for item in listing["items"]} == {
            branch["branch_id"],
            default.value["branch_id"],
        }
        assert all(
            "room_id" not in entry and "project_id" not in entry for entry in listing["items"]
        )

        page = api.invoke("project_agent_chain_history", {**target, "limit": 2}).value
        configuration, root = page["items"]
        assert configuration["parent_node_id"] == root["node_id"]
        assert root["parent_node_id"] == listing["init_node_id"]
        start = api.invoke("project_agent_chain_history", {**target, "before": page["next_cursor"]})
        assert start.value["items"][0]["node_id"] == listing["init_node_id"]
        fork = api.invoke(
            "project_agent_chain_fork",
            {
                **target,
                "node_id": listing["init_node_id"],
                "request_id": "from-init",
                "name": "派生",
            },
        )
        assert fork.value["base_node_id"] == root["node_id"]

        room_a = {"project_id": "a" * 32, "room_id": "b" * 32}
        room_b = {"project_id": "a" * 32, "room_id": "c" * 32}
        request = {
            **target,
            **room_a,
            "client_request_id": "first",
            "text": "第一轮",
            "allow_new": True,
        }
        first = portal.append(**request).value
        assert first["branch_head"] == {
            "branch_id": branch["branch_id"],
            "head_node_id": initial_head,
        }
        run = core.agents.attach_run(agent, "runner")
        assert first["deliveries"][0]["turn_id"] is None
        detail = {
            "agent_id": agent,
            "delivery_id": first["deliveries"][0]["delivery_id"],
            "offset": 0,
        }
        assert portal.read(**room_a, detail=detail).value["data"]
        with pytest.raises(CoreError, match="Room 内没有"):
            portal.read(**room_b, detail=detail)
        assert core.messages.branch_control_turn(BranchTarget(agent, branch["branch_id"])) is None
        finished = core.messages.complete(core.messages.claim(run), "第一轮回复")
        subsequent_head = portal.check_branch(**target).value["head_node_id"]
        assert subsequent_head != initial_head
        second = portal.append(
            **{**request, **room_b, "client_request_id": "second", "text": "第二轮"}
        ).value
        assert second["branch_head"]["head_node_id"] == subsequent_head
        claim = core.messages.claim(run)
        assert [message.text for message in core.messages.context(claim)] == [
            "第一轮",
            "第一轮回复",
        ]
        core.messages.complete(claim, "第二轮回复")

        assert [row["text"] for row in api.branch_transcript(**target).value["turns"]] == [
            "第一轮",
            "第二轮",
        ]
        assert [row["text"] for row in portal.read(**room_a).value["turns"]] == ["第一轮"]
        assert [row["text"] for row in portal.read(**room_b).value["turns"]] == ["第二轮"]
        assert portal.append(**request).value["deliveries"][0]["turn_id"] == finished.turn_id
        with pytest.raises(CoreError, match="分支不存在"):
            portal.append(
                **{**request, "agent_id": other_agent, "client_request_id": "wrong-agent"}
            )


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
