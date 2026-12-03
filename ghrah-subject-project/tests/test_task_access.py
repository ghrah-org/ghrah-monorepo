"""验证任务操作者的显式许可与项目状态。"""

import pytest
from ghrah_kernel.integration.identity import Subject
from ghrah_subject_project.agent_store import AgentStore
from ghrah_subject_project.projects import Projects
from ghrah_subject_project.storage import SubjectError, open_database
from ghrah_subject_project.task_access import ProjectTaskAccess, task_operators


def test_project_task_operators_are_scoped_and_rechecked(tmp_path):
    principal = Subject("ghrah", "task-manager", "service").ref
    with open_database(tmp_path / "project.sqlite3") as db:
        projects = Projects(db)
        first = projects.create("init", request_id="a", name="甲").value["project_id"]
        second = projects.create("init", request_id="b", name="乙").value["project_id"]
        with pytest.raises(ValueError, match="已声明服务"):
            task_operators({first: {"unknown": ["create"]}}, {principal})
        with pytest.raises(ValueError, match="管理动作"):
            task_operators({first: {"task-manager": ["submit"]}}, {principal})

        grants = task_operators({first: {"task-manager": ["create", "get"]}}, {principal})
        authority = ProjectTaskAccess(db, AgentStore(db), grants)
        assert authority.authorize(first, {"principal": principal})["actions"] == ["create", "get"]
        with pytest.raises(SubjectError, match="没有此项目的任务权限"):
            authority.authorize(second, {"principal": principal, "action": "create"})
        with pytest.raises(SubjectError, match="没有此项目的任务权限"):
            authority.authorize(first, {"principal": principal, "action": "verify"})
        with pytest.raises(SubjectError, match="负责人"):
            authority.authorize(
                first, {"principal": principal, "action": "create", "assignee": "f" * 32}
            )
        projects.archive(project_id=first, expected_revision=0)
        with pytest.raises(SubjectError, match="当前不可管理"):
            authority.authorize(first, {"principal": principal, "action": "create"})
