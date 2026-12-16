"""项目目录在浏览器资源和受限句柄上的行为。"""

from pathlib import Path

import pytest
from ghrah_kernel.context import ProviderContext
from ghrah_subject.projects import DEFAULT_ON_RESTART, RESTART_POLICIES, Projects, require_project
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.storage import SubjectError, Write, open_database

ROOT_ACTIONS = ["project_list", "project_create"]
ITEM_ACTIONS = ["project_get", "project_update", "project_archive", "project_restore"]


@pytest.mark.parametrize("browser", [False, True], ids=["handle", "browser"])
async def test_directory_actions(tmp_path: Path, browser: bool) -> None:
    """两种入口都保留首次回执、当前视图和修订冲突的区别。"""
    with open_database(tmp_path / "subject.db") as db:
        protocol = ProjectProtocol(db, data_dir=tmp_path)

        async def call(path: str, action: str, **body: object) -> dict | Write:
            context = ProviderContext("user", "session", None, None, "project", path)
            result = await protocol.invoke(path, context, action, body)
            assert isinstance(result, dict | Write)
            return result

        root = "/browser" if browser else "/"
        granted = ROOT_ACTIONS + ITEM_ACTIONS
        assert protocol.open(root, granted) == (granted if browser else ROOT_ACTIONS)
        args = {"request_id": "first", "name": "甲"}
        created = await call(root, "project_create", **args)
        assert isinstance(created, Write)
        project_id = created.value["project_id"]
        initial = {
            "project_id": project_id,
            "name": "甲",
            "description": "",
            "archived": False,
            "revision": 0,
            "on_restart": "resume",
        }
        assert created == Write(initial, True)
        item = "/browser" if browser else f"/projects/{project_id}"
        identity = {"project_id": project_id} if browser else {}
        assert protocol.open(item, granted) == (granted if browser else ITEM_ACTIONS)
        archived = {**initial, "revision": 1, "archived": True}
        assert await call(item, "project_archive", **identity, expected_revision=0) == Write(
            archived, True
        )
        assert await call(root, "project_create", **args) == Write(initial, False)
        assert await call(item, "project_get", **identity) == archived
        assert await call(root, "project_list") == {"items": [], "next_cursor": None}
        assert await call(root, "project_list", include_archived=True) == {
            "items": [archived],
            "next_cursor": None,
        }
        with pytest.raises(SubjectError) as stale:
            await call(item, "project_archive", **identity, expected_revision=0)
        assert stale.value.code == "REVISION_CONFLICT"
        assert await call(item, "project_archive", **identity, expected_revision=1) == Write(
            archived, False
        )
        assert await call(item, "project_restore", **identity, expected_revision=1) == Write(
            {**initial, "revision": 2}, True
        )
        changes = {"name": "乙", "description": "更新"}
        updated = {**initial, **changes, "revision": 3, "on_restart": "pause"}
        assert await call(
            item, "project_update", **identity, expected_revision=2, **changes, on_restart="pause"
        ) == Write(updated, True)
        assert await call(
            item, "project_update", **identity, expected_revision=3, **changes, on_restart=None
        ) == Write(updated, False)


async def test_project_scope_and_identity(tmp_path: Path) -> None:
    """检查项目入口的授权交集、路径身份和受信主体。"""
    with open_database(tmp_path / "subject.db") as db:
        assert DEFAULT_ON_RESTART == "resume"
        assert RESTART_POLICIES == ("resume", "pause", "drop")
        project = Projects(db).create("user", request_id="first", name="甲").value
        project_id = project["project_id"]
        assert require_project(db, project_id, writable=True)["on_restart"] == DEFAULT_ON_RESTART
        protocol = ProjectProtocol(db, data_dir=tmp_path)
        path = f"/projects/{project_id}"
        assert protocol.open(path, ["project_get", "project_list"]) == ["project_get"]
        with pytest.raises(SubjectError) as denied:
            protocol.open(path, ROOT_ACTIONS)
        assert denied.value.code == "ACCESS_DENIED"
        context = ProviderContext("user", "session", None, None, "project", path)
        result = await protocol.invoke(path, context, "project_get", {"project_id": project_id})
        assert result == project
        other_id = Projects(db).create("user", request_id="second", name="乙").value["project_id"]
        for resource, action, body in (
            (path, "project_get", {"project_id": other_id}),
            ("/browser", "project_get", {}),
            ("/browser", "project_get", {"project_id": project_id, "extra": True}),
            ("/", "project_create", {"request_id": "new", "name": "乙", "principal": "other"}),
        ):
            context = ProviderContext("user", "session", None, None, "project", resource)
            with pytest.raises(SubjectError) as invalid:
                await protocol.invoke(resource, context, action, body)
            assert invalid.value.code == "INVALID_ARGUMENT"
