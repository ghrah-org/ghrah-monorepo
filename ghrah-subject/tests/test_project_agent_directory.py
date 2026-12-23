"""验证项目 Agent 目录在分页前组合应用搜索和筛选。"""

from unittest.mock import Mock

import pytest
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.bootstrap.room_queries import room_queries
from ghrah_subject.project_agents import AgentControl, ProjectAgents
from ghrah_subject.projects import Projects
from ghrah_subject.storage import open_database
from ghrah_subject.workspace_runs import WorkspaceRuns
from ghrah_subject.workspaces import Workspaces
from template_fixture import TemplateFixture


@pytest.mark.asyncio
async def test_agent_search_and_live_filter_scan_past_the_first_page(tmp_path):
    with open_database(tmp_path / "project.sqlite3") as db:
        projects = Projects(db)
        project = projects.create("admin", request_id="local", name="本项目").value["project_id"]
        foreign = projects.create("admin", request_id="foreign", name="外部项目").value[
            "project_id"
        ]
        template = (
            TemplateFixture(db)
            .create(
                "admin",
                request_id="template",
                config={"metadata": {"namespace": "test", "name": "agent"}},
            )
            .value["template_id"]
        )
        ids = [f"{number:032x}" for number in range(1, 106)]
        db.executemany(
            """INSERT INTO project_agents (agent_id, project_id, template_id, template_revision,
                                           name, description, archived)
               VALUES (?, ?, ?, 1, ?, ?, ?)""",
            [
                (agent, project, template, "助手", "说明：Straße 工具 %", index == 101)
                for index, agent in enumerate(ids)
            ]
            + [("f" * 32, foreign, template, "Straße", "工具 %", 0)],
        )
        control = Mock(spec=AgentControl)
        ready = {ids[100], ids[101], ids[104]}

        def statuses(project_id, agent_ids):
            assert project_id == project
            assert len(agent_ids) <= 20
            return {
                agent: {"phase": "ready" if agent in ready else "disabled"} for agent in agent_ids
            }

        control.statuses.side_effect = statuses
        directory = ProjectAgents(
            AgentStore(db),
            WorkspaceRuns(Workspaces(db)),
            Mock(spec=KernelClient),
            "",
            control,
            room_queries(db),
        )
        filters = {"project_id": project, "query": "STRASSE", "phase": "ready", "limit": 1}
        first = await directory.list(**filters)
        assert first == {"items": [], "next_cursor": ids[99]}
        second = await directory.list(**filters, cursor=first["next_cursor"])
        assert [row["agent_id"] for row in second["items"]] == [ids[100]]
        third = await directory.list(**filters, cursor=second["next_cursor"])
        assert [row["agent_id"] for row in third["items"]] == [ids[104]]
        assert third["next_cursor"] is None

        archived = await directory.list(**filters, archive_state="archived")
        assert [row["agent_id"] for row in archived["items"]] == [ids[101]]
        identity = await directory.list(project_id=project, query=ids[104])
        assert [row["agent_id"] for row in identity["items"]] == [ids[104]]
        literal = await directory.list(project_id=project, query="%")
        assert len(literal["items"]) == 20
        no_match = await directory.list(project_id=project, query="Straße_工具")
        assert no_match["items"] == []

        control.statuses.side_effect = ProviderFault("AGENT_CONTROL_FAILED", "Init 不可用")
        unknown = await directory.list(project_id=project, query=ids[104], phase="unavailable")
        assert unknown["items"][0]["runtime"] == {"phase": "unavailable"}
