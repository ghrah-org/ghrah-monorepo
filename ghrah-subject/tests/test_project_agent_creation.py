import sqlite3

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.agents.directory import AgentTemplate, ProjectAgentSource
from ghrah.communication.records import RoomAddress
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_subject.agent_runtime.project_agents import ProjectAgents
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.template_store import Templates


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
        api = ProjectAgents(core, library, None)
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
        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools), None)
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


def test_project_session_reads_page_history_and_check_agent_and_room(tmp_path):
    project_id, room_id, other_room_id = "a" * 32, "b" * 32, "c" * 32
    with open_core(tmp_path / "core.sqlite3") as core:
        template = AgentTemplate("template")
        agent_id, _ = core.agents.create_project_agent(
            ProjectAgentSource(project_id, "1" * 32, "first", 1, 1, 0), template, tuple
        )
        other_agent, _ = core.agents.create_project_agent(
            ProjectAgentSource(project_id, "2" * 32, "second", 1, 1, 0), template, tuple
        )
        (independent,) = core.agents.sessions(agent_id)
        session, _ = core.agents.ensure_room_session(project_id, agent_id, room_id)
        foreign, _ = core.agents.ensure_room_session(project_id, other_agent, room_id)
        for index in range(20):
            core.agents.create_session(agent_id, f"独立会话 {index}")

        api = ProjectAgents(core, AbilityLibrary(core, None, core_tools), None)
        scope = {"project_id": project_id, "agent_id": agent_id}
        first = api.sessions(**scope)
        second = api.sessions(**scope, cursor=first.value["next_cursor"])
        assert first.reported_effect == second.reported_effect == "NO_EFFECT"
        assert len(first.value["items"]) == 20 and second.value["next_cursor"] is None
        sessions = [*first.value["items"], *second.value["items"]]
        assert {item["session_id"] for item in sessions} == {
            item.session_id for item in core.agents.sessions(agent_id)
        }
        assert {item["session_id"] for item in sessions if item["room_id"] == room_id} == {
            session.session_id
        }

        target = core.messages.default_target(agent_id, session.session_id)
        for index in range(21):
            core.messages.accept_external_many(
                "viewer",
                (target,),
                Submission(f"turn-{index}", f"第 {index} 轮"),
                room=RoomAddress(project_id, room_id),
            )
        core.messages.accept_external_many(
            "viewer",
            (target,),
            Submission("wrong-room", "不在会话绑定的 Room"),
            room=RoomAddress(project_id, other_room_id),
        )
        core.messages.accept_external_many(
            "viewer",
            (core.messages.default_target(agent_id, independent.session_id),),
            Submission("independent", "独立会话输入"),
        )
        recent = api.session_history(**scope, session_id=session.session_id, room_id=room_id)
        earlier = api.session_history(
            **scope,
            session_id=session.session_id,
            room_id=room_id,
            before=recent.value["next_before"],
        )
        assert recent.reported_effect == earlier.reported_effect == "NO_EFFECT"
        assert [turn["text"] for turn in earlier.value["turns"] + recent.value["turns"]] == [
            f"第 {index} 轮" for index in range(21)
        ]
        assert earlier.value["next_before"] is None
        assert (
            api.session_history(**scope, session_id=independent.session_id).value["turns"][0][
                "text"
            ]
            == "独立会话输入"
        )
        for session_id, room in (
            (foreign.session_id, room_id),
            (session.session_id, None),
            (session.session_id, other_room_id),
            (independent.session_id, room_id),
        ):
            with pytest.raises(CoreError, match="会话不存在"):
                api.session_history(**scope, session_id=session_id, room_id=room)
