"""验证活动 Agent 归属和精确实例撤回。"""

import pytest
from ghrah_subject_project.agent_access import ProjectAgentAccess
from ghrah_subject_project.agent_store import AgentStore
from ghrah_subject_project.projects import Projects
from ghrah_subject_project.storage import SubjectError, open_database
from ghrah_subject_project.template_store import Templates


def test_active_agent_resolution_rechecks_membership_and_withdraws_exact_instance(tmp_path):
    with open_database(tmp_path / "project.sqlite3") as db:
        projects, agents = Projects(db), AgentStore(db)
        a = projects.create("admin", request_id="a", name="甲").value["project_id"]
        b = projects.create("admin", request_id="b", name="乙").value["project_id"]
        template = (
            Templates(db)
            .create(
                "admin",
                request_id="template",
                config={"namespace": "demo", "name": "default", "system_prompt": ""},
            )
            .value["template_id"]
        )
        agent_id = "a" * 32
        prepared, _ = agents.prepare("admin", "agent", a, template, 1, "Agent", "", [])
        agents.finish(prepared["request_id"], agent_id)
        current = {
            "service": f"project-agent:{agent_id}",
            "project_id": a,
            "agent_id": agent_id,
            "instance_id": "1" * 32,
            "domain_id": "domain:101",
        }
        access = ProjectAgentAccess(agents)
        identity = {"project_id": a, "agent_id": agent_id}
        assert access.check_start(identity) == {"allowed": True}
        assert access.check_start({**identity, "project_id": b}) == {"allowed": False}
        assert not access.admit({"service": "ordinary", "domain_id": "other"})
        assert access.admit(current)
        assert not access.admit(current)
        lookup = {"caller_domain_id": "domain:101"}
        assert access.resolve(a, lookup)["agent_id"] == agent_id
        with pytest.raises(SubjectError) as crossed:
            access.resolve(b, lookup)
        assert crossed.value.code == "ACCESS_DENIED"
        with pytest.raises(SubjectError, match="已有活动实例"):
            access.admit({**current, "domain_id": "different"})

        agents.archive(project_id=a, agent_id=agent_id, expected_revision=0, archived=True)
        assert access.check_start(identity) == {"allowed": False}
        with pytest.raises(SubjectError) as archived:
            access.resolve(a, lookup)
        assert archived.value.code == "ACCESS_DENIED"
        agents.archive(project_id=a, agent_id=agent_id, expected_revision=1, archived=False)
        assert access.resolve(a, lookup)["instance_id"] == current["instance_id"]
        projects.archive(project_id=a, expected_revision=0)
        assert access.check_start(identity) == {"allowed": False}
        with pytest.raises(SubjectError) as archived_project:
            access.resolve(a, lookup)
        assert archived_project.value.code == "ACCESS_DENIED"
        projects.restore(project_id=a, expected_revision=1)
        assert access.check_start(identity) == {"allowed": True}
        args = {"project_id": a, "name": "甲", "description": ""}
        for rev, policy in enumerate(("pause", "drop"), start=2):
            changed = projects.update(**args, expected_revision=rev, on_restart=policy)
            assert changed.value["on_restart"] == policy
            assert access.check_start(identity) == {"allowed": False, "recovery": policy}
        assert not projects.update(**args, expected_revision=4).changed
        with pytest.raises(SubjectError, match="重启恢复策略无效"):
            projects.update(**args, expected_revision=4, on_restart="unknown")

        assert access.withdraw(current)
        replacement = {**current, "domain_id": "domain:102", "instance_id": "2" * 32}
        assert access.admit(replacement)
        assert not access.withdraw(current)
        assert not access.withdraw({**current, "domain_id": "domain:102"})
        with pytest.raises(SubjectError) as stale:
            access.resolve(a, lookup)
        assert stale.value.code == "ACCESS_DENIED"
        assert access.resolve(a, {"caller_domain_id": "domain:102"})["instance_id"] == "2" * 32
