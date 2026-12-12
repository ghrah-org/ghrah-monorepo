import sqlite3

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate
from ghrah.communication.records import BranchTarget, RoomAddress
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.project_runtime.project_agents import ProjectAgents
from ghrah_core.project_runtime.project_sources import ProjectAgentSource, ProjectSources
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.template_store import Templates


def test_template_defaults_can_be_narrowed_renamed_and_replayed(tmp_path):
    info = {
        "package": "ghrah.core",
        "version": "0.1.0",
        "member": "branch_info",
        "kind": "operation",
    }
    ask = {"package": "ghrah.human_input", "version": "0.1.0", "member": "ask", "kind": "operation"}
    core_path = tmp_path / "core.sqlite3"
    with open_database(tmp_path / "subject.sqlite3") as db, open_core(core_path) as core:
        project = Projects(db).create("creator", request_id="p", name="项目").value["project_id"]
        template = (
            Templates(db)
            .create(
                "creator",
                request_id="t",
                config={
                    "namespace": "demo",
                    "name": "agent",
                    "abilities": [
                        {**info, "default_binding": "branch_info"},
                        {**ask, "default_binding": "ask"},
                    ],
                },
            )
            .value
        )
        store = AgentStore(db)
        args = (project, template["template_id"], 1, "项目 Agent", "")
        complete, _ = store.prepare("creator", "all", *args, None)
        assert [item["default_binding"] for item in complete["abilities"]] == [
            "branch_info",
            "ask",
        ]
        narrowed, _ = store.prepare("creator", "one", *args, [{**info, "default_binding": "info"}])
        assert narrowed["abilities"] == [{**info, "default_binding": "info"}]
        assert store.prepare("creator", "all", *args, [ask, info])[0] == complete

        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        before = api.create(**narrowed)
        agent = before.value["agent_id"]
        assert len(core.action_chains.branches(agent)) == 1
        assert core.abilities.granted_members(agent) == (
            ToolRef("ghrah.core", "0.1.0", "branch_info"),
        )
        original = core.abilities.binding_snapshot(agent)
        assert [binding["name"] for binding in original["bindings"]] == ["info"]
        with pytest.raises(CoreError, match="创建编号"):
            api.create(**(narrowed | {"abilities": [{**info, "default_binding": "other"}]}))

        core.abilities.revoke(agent, ToolRef("ghrah.core", "0.1.0", "branch_info"))
        assert not core.abilities.binding_snapshot(agent)["bindings"]

        db_core = core.abilities._db
        db_core.execute("""
            CREATE TRIGGER fail_default BEFORE INSERT ON tool_bindings WHEN new.name = 'ask'
            BEGIN SELECT RAISE(ABORT, 'fail default'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="fail default"):
            api.create(**complete)
        for table in (
            "agents",
            "action_chain_branches",
            "action_chain_nodes",
            "agent_configuration_seeds",
            "ability_grants",
            "project_agent_sources",
        ):
            assert db_core.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == (
                2 if table == "ability_grants" else 1
            )
        assert db_core.execute("SELECT count(*) FROM tool_bindings").fetchone()[0] == 0
        db_core.execute("DROP TRIGGER fail_default")

    with open_core(core_path) as core:
        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        assert api.create(**narrowed).value == before.value
        assert not core.abilities.binding_snapshot(agent)["bindings"]
        receipt = api.create(**(complete | {"abilities": list(reversed(complete["abilities"]))}))
        assert api.create(**complete).value == receipt.value
        assert [
            item["name"]
            for item in core.abilities.binding_snapshot(receipt.value["agent_id"])["bindings"]
        ] == ["ask", "branch_info"]


def test_replay_core_receipt_after_subject_registration_rolls_back(tmp_path):
    subject_path = tmp_path / "subject.sqlite3"
    core_path = tmp_path / "core.sqlite3"
    selected = {
        "package": "ghrah.core",
        "version": "0.1.0",
        "member": "end_task",
        "kind": "operation",
    }
    with open_database(subject_path) as db, open_core(core_path) as core:
        project_id = Projects(db).create("creator", request_id="p", name="项目").value["project_id"]
        templates = Templates(db)
        version = templates.create(
            "creator",
            request_id="t",
            config={
                "namespace": "demo",
                "name": "agent",
                "system_prompt": "旧修订",
                "abilities": [selected],
            },
        ).value
        args = "creator", "one", project_id, version["template_id"], 1, "项目 Agent", "", [selected]
        store = AgentStore(db)
        payload, existing = store.prepare(*args)
        assert existing is None
        with pytest.raises(SubjectError, match="不属于该模板修订"):
            store.prepare(*(("creator", "bad", *args[2:-1]) + ([{**selected, "version": "9"}],)))
        # The deployment has changed since the template was saved.
        library = AbilityLibrary(core, None, core_tools)
        api = ProjectAgents(core, library)
        with pytest.raises(CoreError, match="能力成员版本"):
            api.create(**(payload | {"abilities": [{**selected, "version": "9"}]}))
        assert core.agents.list() == ()
        receipt = api.create(**payload).value
        assert receipt["request_id"] == payload["request_id"]
        db.execute("""
            CREATE TRIGGER fail_relation BEFORE INSERT ON project_agents
            BEGIN SELECT RAISE(ABORT, 'fail relation'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="fail relation"):
            store.finish(payload["request_id"], receipt["agent_id"])
        assert store.list(project_id=project_id)["items"] == []
        db.execute("DROP TRIGGER fail_relation")

    with open_database(subject_path) as db, open_core(core_path) as core:
        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        store = AgentStore(db)
        again, existing = store.prepare(*args)
        assert existing is None and again == payload
        recovered = api.create(**again)
        assert recovered.reported_effect == "NO_EFFECT" and recovered.value == receipt
        row = store.finish(payload["request_id"], receipt["agent_id"])
        assert row.changed and row.value["template_revision"] == 1
        assert store.prepare(*args)[1] == receipt["agent_id"]
        assert len(core.agents.list()) == 1
        assert core.agents.get(receipt["agent_id"]).system_prompt == "旧修订"
        grants = core.abilities.granted_members(receipt["agent_id"])
        assert grants == (ToolRef("ghrah.core", "0.1.0", "end_task"),)


def test_project_branch_reads_page_history_and_check_agent_and_room(tmp_path):
    project_id, room_id, other_room_id = "a" * 32, "b" * 32, "c" * 32
    with open_core(tmp_path / "core.sqlite3") as core:
        template = AgentTemplate("template")
        agent_id, _ = ProjectSources(core.agents).create(
            ProjectAgentSource(project_id, "1" * 32, "first", 1, 1, 0), template, tuple
        )
        other_agent, _ = ProjectSources(core.agents).create(
            ProjectAgentSource(project_id, "2" * 32, "second", 1, 1, 0), template, tuple
        )
        room = RoomAddress(project_id, room_id)
        independent = core.action_chains.default_branch(agent_id)
        member, _ = core.contexts.create_branch(agent_id, "Room 收件", "named")
        foreign = core.action_chains.default_branch(other_agent)
        extra = [
            core.contexts.create_branch(agent_id, f"独立分支 {index}", f"branch-{index}")[0]
            for index in range(20)
        ]

        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools))
        scope = {"agent_id": agent_id}
        first = api.branch_directory(**scope)
        second = api.branch_directory(**scope, cursor=first.value["next_cursor"])
        assert first.reported_effect == second.reported_effect == "NO_EFFECT"
        assert len(first.value["items"]) == 20 and second.value["next_cursor"] is None
        branches = [*first.value["items"], *second.value["items"]]
        assert {item["branch_id"] for item in branches} == {
            member["branch_id"],
            independent.branch_id,
            *(item["branch_id"] for item in extra),
        }
        assert all("room_id" not in item for item in branches)
        assert all("session_id" not in item for item in branches)

        target = BranchTarget(agent_id, member["branch_id"])
        for index in range(21):
            core.messages.accept_external_many(
                "viewer", (target,), Submission(f"turn-{index}", f"第 {index} 轮"), room=room
            )
        core.messages.accept_external_many(
            "viewer",
            (target,),
            Submission("wrong-room", "不在当前 Room 的消息"),
            room=RoomAddress(project_id, other_room_id),
        )
        core.messages.accept_external_many(
            "viewer",
            (BranchTarget(agent_id, independent.branch_id),),
            Submission("independent", "独立分支输入"),
        )
        address = {
            **scope,
            "project_id": project_id,
            "branch_id": member["branch_id"],
            "room_id": room_id,
        }
        recent = api.branch_transcript(**address)
        earlier = api.branch_transcript(**address, before=recent.value["next_before"])
        assert recent.reported_effect == earlier.reported_effect == "NO_EFFECT"
        turns = earlier.value["turns"] + recent.value["turns"]
        assert [turn["text"] for turn in turns] == [f"第 {index} 轮" for index in range(21)]
        assert all("session_id" not in turn for turn in turns)
        assert earlier.value["next_before"] is None
        assert (
            api.branch_transcript(**scope, branch_id=independent.branch_id).value["turns"][0][
                "text"
            ]
            == "独立分支输入"
        )
        assert (
            len(api.branch_transcript(**scope, branch_id=member["branch_id"]).value["turns"]) == 20
        )
        other = api.branch_transcript(**{**address, "room_id": other_room_id}).value["turns"]
        assert [item["text"] for item in other] == ["不在当前 Room 的消息"]
        assert (
            api.branch_transcript(**{**address, "branch_id": independent.branch_id}).value["turns"]
            == []
        )
        with pytest.raises(CoreError, match="分支不存在"):
            api.branch_transcript(**{**address, "branch_id": foreign.branch_id})
