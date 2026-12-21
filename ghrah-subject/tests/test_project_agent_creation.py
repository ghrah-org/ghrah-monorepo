import json
import sqlite3

import pytest
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.communication.records import (
    BranchTarget,
    RoomAddress,
)
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import SUBJECT_PRINCIPAL
from ghrah.project_runtime.project_agents import ProjectAgents
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.template_store import Templates


def test_template_snapshot_keeps_all_members_and_binds_only_selected(tmp_path):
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
                    "metadata": {"namespace": "demo", "name": "agent"},
                    "available_members": [
                        {
                            "namespace": "ghrah",
                            "name": "core",
                            "member": "ghrah.core.branch_info",
                            "type": "operation",
                            "version": "0.1.0",
                            "ability_type": "external",
                        },
                        {
                            "namespace": "ghrah",
                            "name": "human_input",
                            "member": "ghrah.human_input.ask",
                            "type": "operation",
                            "version": "0.1.0",
                            "ability_type": "external",
                        },
                    ],
                    "permission_request": {"auto_approve": ["branch_info"]},
                },
            )
            .value
        )
        store = AgentStore(db)
        args = (project, template["template_id"], 1, "项目 Agent", "")
        complete, _ = store.prepare("creator", "all", *args, None)
        assert complete["abilities"] == [info, ask]
        assert complete["visible_abilities"] == [info, ask]
        narrowed, _ = store.prepare("creator", "one", *args, [info])
        assert narrowed["abilities"] == [info]
        assert narrowed["visible_abilities"] == [info, ask]
        assert store.prepare("creator", "all", *args, [ask, info])[0] == complete
        with pytest.raises(SubjectError, match="能力成员引用无效"):
            store.prepare("creator", "rejected", *args, [{**info, "default_binding": "info"}])

        api = AgentManagement(core, AbilityLibrary(core, None, core_tools))
        before, created = api.create(SUBJECT_PRINCIPAL, **narrowed)
        assert created
        agent = before["agent_id"]
        assert len(core.action_chains.branches(agent)) == 1
        assert core.abilities.granted_members(agent) == (
            ToolRef("ghrah.core", "0.1.0", "branch_info"),
        )
        assert [item["name"] for item in core.abilities.binding_snapshot(agent)["bindings"]] == [
            "branch_info"
        ]
        snapshots = {
            item["member"]: item
            for item in json.loads(
                core.agents._db.execute(
                    "SELECT members FROM agent_instances WHERE agent_id = ?", (agent,)
                ).fetchone()[0]
            )
        }
        branch_axes = snapshots["ghrah.core.branch_info"]["axes"]
        assert branch_axes["visible"] is True
        assert branch_axes["bind"] is True
        assert set(branch_axes["tools"]) == {"branch_info"}
        assert branch_axes["tools"]["branch_info"]["default"] is True
        assert isinstance(branch_axes["tools"]["branch_info"]["id"], str)
        assert snapshots["ghrah.human_input.ask"]["axes"] == {"visible": True, "bind": False}
        with pytest.raises(CoreError, match="能力成员引用无效"):
            api.create(
                SUBJECT_PRINCIPAL,
                **(narrowed | {"abilities": [{**info, "default_binding": "other"}]}),
            )

        # 原有的工具绑定管理不随创建入口移除；默认别名替换同成员的自动派生名。
        branch_ref = ToolRef("ghrah.core", "0.1.0", "branch_info")
        core.abilities.bind(agent, "info", branch_ref)
        assert [
            binding["name"] for binding in core.abilities.binding_snapshot(agent)["bindings"]
        ] == ["info"]
        core.abilities.revoke(agent, branch_ref)
        assert not core.abilities.binding_snapshot(agent)["bindings"]

    with open_core(core_path) as core:
        api = AgentManagement(core, AbilityLibrary(core, None, core_tools))
        assert api.create(SUBJECT_PRINCIPAL, **narrowed) == (before, False)
        assert not core.abilities.binding_snapshot(agent)["bindings"]
        receipt, created = api.create(
            SUBJECT_PRINCIPAL, **(complete | {"abilities": list(reversed(complete["abilities"]))})
        )
        assert created
        assert api.create(SUBJECT_PRINCIPAL, **complete) == (receipt, False)
        assert {
            binding["name"]
            for binding in core.abilities.binding_snapshot(receipt["agent_id"])["bindings"]
        } == {"branch_info", "ask"}
        assert len(core.abilities.granted_members(receipt["agent_id"])) == 2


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
                "metadata": {"namespace": "demo", "name": "agent"},
                "prompt": {"system_prompt": "旧修订"},
                "available_members": [
                    {
                        "namespace": "ghrah",
                        "name": "core",
                        "member": "ghrah.core.end_task",
                        "type": "operation",
                        "version": "0.1.0",
                        "ability_type": "external",
                    }
                ],
            },
        ).value
        args = "creator", "one", project_id, version["template_id"], 1, "项目 Agent", "", [selected]
        store = AgentStore(db)
        payload, existing = store.prepare(*args)
        assert existing is None
        assert set(payload) == {
            "name",
            "request_id",
            "model_endpoint",
            "system_prompt",
            "max_iterations",
            "communication_timeout",
            "abilities",
            "visible_abilities",
        }
        assert payload["visible_abilities"] == [selected]
        with pytest.raises(SubjectError, match="不属于该模板修订"):
            store.prepare(*(("creator", "bad", *args[2:-1]) + ([{**selected, "version": "9"}],)))
        # The deployment has changed since the template was saved.
        library = AbilityLibrary(core, None, core_tools)
        api = AgentManagement(core, library)
        with pytest.raises(CoreError, match="能力成员版本"):
            api.create(
                SUBJECT_PRINCIPAL,
                **(
                    payload
                    | {
                        "abilities": [{**selected, "version": "9"}],
                        "visible_abilities": [{**selected, "version": "9"}],
                    }
                ),
            )
        assert core.agents.list() == ()
        receipt, created = api.create(SUBJECT_PRINCIPAL, **payload)
        assert created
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
        api = AgentManagement(core, AbilityLibrary(core, None, core_tools))
        store = AgentStore(db)
        again, existing = store.prepare(*args)
        assert existing is None and again == payload
        recovered = api.create(SUBJECT_PRINCIPAL, **again)
        assert recovered == (receipt, False)
        row = store.finish(payload["request_id"], receipt["agent_id"])
        assert row.changed and row.value["template_revision"] == 1
        assert store.prepare(*args)[1] == receipt["agent_id"]
        assert len(core.agents.list()) == 1
        assert core.agents.get(receipt["agent_id"]).system_prompt == "旧修订"
        grants = core.abilities.granted_members(receipt["agent_id"])
        assert grants == (ToolRef("ghrah.core", "0.1.0", "end_task"),)


def test_creation_only_grants_members_and_rejects_bindings_for_all_packages(tmp_path):
    core_member = {
        "namespace": "ghrah",
        "name": "core",
        "member": "ghrah.core.search_tools",
        "type": "operation",
        "version": "0.2.0",
        "ability_type": "kernel",
    }
    external_member = {
        "namespace": "demo",
        "name": "files",
        "member": "demo.files.read_file",
        "type": "operation",
        "version": "1.2.0",
        "ability_type": "external",
    }
    with open_database(tmp_path / "subject.sqlite3") as db:
        project = Projects(db).create("creator", request_id="p", name="项目").value["project_id"]
        template = (
            Templates(db)
            .create(
                "creator",
                request_id="t",
                config={
                    "metadata": {"namespace": "demo", "name": "agent"},
                    "available_members": [core_member, external_member],
                },
            )
            .value
        )
        store = AgentStore(db)
        args = ("creator", "all", project, template["template_id"], 1, "项目 Agent", "")
        payload, _ = store.prepare(*args, None)
        assert payload["abilities"] == [
            {
                "package": "demo.files",
                "version": "1.2.0",
                "member": "read_file",
                "kind": "operation",
            },
            {
                "package": "ghrah.core",
                "version": "0.2.0",
                "member": "search_tools",
                "kind": "operation",
            },
        ]
        for member, alias in ((core_member, "search_tools"), (external_member, "read")):
            with pytest.raises(SubjectError, match="能力成员引用无效"):
                store.prepare(
                    *(args[:1] + ("rejected",) + args[2:]),
                    [{**member, "default_binding": alias}],
                )


def test_system_entry_template_only_grants_selected_operation(tmp_path):
    with (
        open_database(tmp_path / "subject.sqlite3") as db,
        open_core(tmp_path / "core.sqlite3") as core,
    ):
        project = Projects(db).create("creator", request_id="p", name="项目").value["project_id"]
        template = (
            Templates(db)
            .create(
                "creator",
                request_id="t",
                config={
                    "metadata": {"namespace": "demo", "name": "agent"},
                    "available_members": [
                        {
                            "namespace": "ghrah",
                            "name": "core",
                            "member": "ghrah.core.search_tools",
                            "type": "operation",
                            "version": "0.2.0",
                            "ability_type": "kernel",
                        }
                    ],
                },
            )
            .value
        )
        store = AgentStore(db)
        payload, _ = store.prepare(
            "creator",
            "core-only",
            project,
            template["template_id"],
            1,
            "项目 Agent",
            "",
            [
                {
                    "namespace": "ghrah",
                    "name": "core",
                    "member": "ghrah.core.search_tools",
                    "type": "operation",
                    "version": "0.2.0",
                    "ability_type": "kernel",
                }
            ],
        )
        api = AgentManagement(core, AbilityLibrary(core, None, core_tools))
        receipt, created = api.create(SUBJECT_PRINCIPAL, **payload)
        assert created
        agent = receipt["agent_id"]
        ref = ToolRef("ghrah.core", "0.2.0", "search_tools")
        assert core.abilities.granted_members(agent) == (ref,)
        assert core.abilities.binding_snapshot(agent)["bindings"] == []
        snapshots = json.loads(
            core.agents._db.execute(
                "SELECT members FROM agent_instances WHERE agent_id = ?", (agent,)
            ).fetchone()[0]
        )
        axes = snapshots[0]["axes"]
        assert axes["visible"] is True
        assert axes["bind"] is True
        assert set(axes["tools"]) == {"search_tools"}
        assert axes["tools"]["search_tools"]["default"] is True
        assert isinstance(axes["tools"]["search_tools"]["id"], str)


def test_project_branch_reads_page_history_and_check_agent_and_room(tmp_path):
    project_id, room_id, other_room_id = "a" * 32, "b" * 32, "c" * 32
    with open_core(tmp_path / "core.sqlite3") as core:
        library = AbilityLibrary(core, None, core_tools)
        management = AgentManagement(core, library)
        agent_id = management.create(SUBJECT_PRINCIPAL, request_id="first", name="first")[0][
            "agent_id"
        ]
        other_agent = management.create(SUBJECT_PRINCIPAL, request_id="second", name="second")[0][
            "agent_id"
        ]
        room = RoomAddress(project_id, room_id)
        independent = core.action_chains.default_branch(agent_id)
        member, _ = core.contexts.create_branch(agent_id, "Room 收件", "named")
        foreign = core.action_chains.default_branch(other_agent)
        extra = [
            core.contexts.create_branch(agent_id, f"独立分支 {index}", f"branch-{index}")[0]
            for index in range(20)
        ]

        api = ProjectAgents(core, library)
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
