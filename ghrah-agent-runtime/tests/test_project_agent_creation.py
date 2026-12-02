import sqlite3

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.ability.records import ToolRef
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_agent_runtime.project_agents import ProjectAgents
from ghrah_subject_project.agent_store import AgentStore
from ghrah_subject_project.projects import Projects
from ghrah_subject_project.storage import SubjectError, open_database
from ghrah_subject_project.template_store import Templates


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
