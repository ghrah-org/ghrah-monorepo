"""精确模板修订和未受理的项目创建请求。"""

import pytest
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.projects import Projects
from ghrah_subject.storage import open_database
from template_fixture import TemplateFixture


@pytest.fixture
def creation(tmp_path):
    with open_database(tmp_path / "project.sqlite3") as db:
        project = Projects(db).create("owner", request_id="p", name="项目").value
        template = (
            TemplateFixture(db)
            .create(
                "owner",
                request_id="t",
                config={
                    "metadata": {"namespace": "test", "name": "writer"},
                    "prompt": {"system_prompt": "历史修订\n"},
                    "available_members": [
                        {
                            "namespace": "test",
                            "name": "pkg",
                            "member": "test.pkg." + kind,
                            "type": kind,
                            "ability_type": "external",
                            "version": "1.0.0",
                        }
                        for kind in ("skill", "mcp", "operation")
                    ],
                },
            )
            .value
        )
        TemplateFixture(db).update(
            template_id=template["template_id"],
            expected_revision=1,
            config={"prompt": {"system_prompt": "新修订"}},
        )
        yield (
            db,
            ProjectAgentCreateInputDTO(
                "request", project["project_id"], template["template_id"], 1, "作者"
            ),
        )
