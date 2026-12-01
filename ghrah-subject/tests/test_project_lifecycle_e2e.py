# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Project archive/restore Root freeze integration across Subject restarts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2
from ouroboros import Context  # type: ignore[import-untyped]

from ghrah.subject.config import AbilityConfig, ProjectConfig, SubjectConfig, TaskStoreConfig
from ghrah.subject.project.models import ProjectRecord, WorkspaceMount, make_project_record
from ghrah.subject.project.paths import ProjectPaths
from ghrah.subject.runtime.ouroboros_bridge import bridge_command
from ghrah.subject.units import mount_builtin_units
from ghrah.subject.workspace.locator import path_to_locator


def _config(tmp_path: Path) -> SubjectConfig:
    return SubjectConfig(
        workspace_root=str(tmp_path / "workspace"),
        db_path=str(tmp_path / "subject.db"),
        manifest_root=str(tmp_path / "manifests"),
        taskstore_slice=TaskStoreConfig(db_path=str(tmp_path / "taskstore.sqlite3")),
        project_slice=ProjectConfig(
            default_root_locator_template=str(tmp_path / "projects/{project_id}")
        ),
    )


def _data(result: dict[str, Any]) -> dict[str, Any]:
    assert result["success"], result
    return result["data"]


async def test_archived_project_stays_frozen_after_restart_until_restore(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        project = _data(
            await bridge_command(
                ctx,
                "project_create",
                {"name": "restart-frozen", "writable_workspaces": []},
            )
        )["project"]
        task = _data(
            await bridge_command(
                ctx,
                "task_create",
                {"title": "task", "project_id": project["project_id"]},
            )
        )["task"]
        room = _data(
            await bridge_command(
                ctx,
                "room_create",
                {"name": "room", "project_id": project["project_id"]},
            )
        )["room"]

        entry = _data(
            await bridge_command(
                ctx,
                "room_send",
                {
                    "room_id": room["room_id"],
                    "author": "human:user",
                    "author_type": "human",
                    "data": {
                        "message": "更新需求数量",
                        "chat_action": {
                            "action": "requirement.update",
                            "payload": {"change_request": "数量改为 30"},
                        },
                    },
                },
            )
        )["entry"]
        actions = _data(
            await bridge_command(ctx, "chat_action_list", {"room_id": room["room_id"], "limit": 20})
        )["actions"]
        assert len(actions) == 1
        assert actions[0]["action"] == "requirement.update"
        assert actions[0]["status"] == "sent"
        assert actions[0]["room_log_id"] == entry["id"]
        invalid = await bridge_command(
            ctx,
            "room_send",
            {
                "room_id": room["room_id"],
                "author": "human:user",
                "author_type": "human",
                "data": {
                    "message": "非法动作不应落库",
                    "chat_action": {"action": "", "payload": {}},
                },
            },
        )
        assert invalid["success"] is False
        assert invalid["error"].startswith("invalid payload:")
        persisted = _data(
            await bridge_command(ctx, "chat_action_list", {"room_id": room["room_id"], "limit": 20})
        )["actions"]
        assert len(persisted) == 1
        archived = _data(
            await bridge_command(
                ctx,
                "project_archive",
                {
                    "project_id": project["project_id"],
                    "expected_version": project["version"],
                },
            )
        )["project"]

    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        task_store = ctx.get("task_store")
        room_store = ctx.get("room_store")
        assert project["project_id"] in task_store._frozen_projects
        assert project["project_id"] in room_store._frozen_projects
        assert task_store._known_roots.get(project["project_id"]) == project["project_root_locator"]
        assert task_store._task_projects.get(task["task_id"]) == project["project_id"]
        assert room_store._room_projects.get(room["room_id"]) == project["project_id"]
        archived_list = _data(await bridge_command(ctx, "project_list", {"archived": True}))
        assert [item["project_id"] for item in archived_list["projects"]] == [project["project_id"]]
        blocked_task = await bridge_command(ctx, "task_get", {"task_id": task["task_id"]})
        blocked_room = await bridge_command(ctx, "room_get", {"room_id": room["room_id"]})
        assert blocked_task["error"] == "resource_archived"
        assert blocked_room["error"] == "project_archived"

        restored = _data(
            await bridge_command(
                ctx,
                "project_restore",
                {
                    "project_id": project["project_id"],
                    "expected_version": archived["version"],
                },
            )
        )["project"]
        assert restored["archived_at"] is None
        assert restored["status"] == "stopped"
        assert (
            _data(await bridge_command(ctx, "task_get", {"task_id": task["task_id"]}))["task"][
                "task_id"
            ]
            == task["task_id"]
        )
        assert (
            _data(await bridge_command(ctx, "room_get", {"room_id": room["room_id"]}))["room"][
                "room_id"
            ]
            == room["room_id"]
        )
        restored_actions = _data(
            await bridge_command(ctx, "chat_action_list", {"room_id": room["room_id"], "limit": 20})
        )["actions"]
        assert [item["action_id"] for item in restored_actions] == [
            item["action_id"] for item in persisted
        ]


async def test_project_rest_lifecycle_e2e(tmp_path: Path) -> None:
    """REST 全流程（真实 ASGI + 完整 unit 装配）。

    建项目 → 加房间 → 归档 → 恢复 → 删除门禁（409 + 房间数）→ 级联删除；
    断言 ``project_*`` 事件仍触发、desired-state 投影沿用命令总线、Root 被清理。
    """
    from ghrah.subject.runtime.service_keys import OBSERVER_ENDPOINT
    from ghrah.subject.workspace.locator import locator_to_path

    config = _config(tmp_path)
    async with Context() as ctx:
        events: list[str] = []

        def collect(name: str):
            def append(_payload: Any) -> None:
                events.append(name)

            return append

        for event_name in (
            "project_created",
            "project_archived",
            "project_restored",
            "project_deleted",
        ):
            ctx.on(f"event/{event_name}", collect(event_name))

        await mount_builtin_units(ctx, config, profile="full")
        app = ctx.get(OBSERVER_ENDPOINT.name).app
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            created = await client.post(
                "/api/v1/projects",
                json={"name": "rest-e2e", "writable_workspaces": []},
            )
            assert created.status_code == 201, created.text
            project = created.json()
            project_id = project["project_id"]
            assert created.headers["location"] == f"/api/v1/projects/{project_id}"

            attachment_url = f"/api/v1/projects/{project_id}/attachments"
            upload = await client.post(
                attachment_url, content=b"video", headers={"Content-Type": "video/mp4"}
            )
            assert upload.status_code == 201, upload.text
            attachment_id = upload.json()["attachment_id"]

            room = _data(
                await bridge_command(
                    ctx,
                    "room_create",
                    {"name": "room", "project_id": project_id},
                )
            )["room"]

            archived = await client.post(
                f"/api/v1/projects/{project_id}/archive",
                json={"expected_version": project["version"]},
            )
            assert archived.status_code == 200, archived.text
            assert archived.json()["archived_at"] is not None

            rejected_upload = await client.post(
                attachment_url, content=b"new video", headers={"Content-Type": "video/mp4"}
            )
            assert rejected_upload.status_code == 409, rejected_upload.text
            assert rejected_upload.json()["error"]["code"] == "project_archived"
            saved_video = await client.get(f"{attachment_url}/{attachment_id}")
            assert saved_video.content == b"video"

            restored = await client.post(
                f"/api/v1/projects/{project_id}/restore",
                json={"expected_version": archived.json()["version"]},
            )
            assert restored.status_code == 200, restored.text
            assert restored.json()["archived_at"] is None

            blocked = await client.delete(
                f"/api/v1/projects/{project_id}",
                params={"expected_version": restored.json()["version"]},
            )
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()["error"]["detail"]["room_count"] == 1

            deleted = await client.delete(
                f"/api/v1/projects/{project_id}",
                params={
                    "expected_version": restored.json()["version"],
                    "cascade_rooms": "true",
                },
            )
            assert deleted.status_code == 200, deleted.text
            deleted_body = deleted.json()
            assert deleted_body["deleted"] is True
            assert deleted_body["storage_purged"] is True
            assert deleted_body["rooms_deleted"] == 1

            gone = await client.get(f"/api/v1/projects/{project_id}")
            assert gone.status_code == 404
            assert (await client.get(f"{attachment_url}/{attachment_id}")).status_code == 404

        assert room["room_id"]
        assert events == [
            "project_created",
            "project_archived",
            "project_restored",
            "project_deleted",
        ]
        assert not Path(locator_to_path(project["project_root_locator"])).exists()


async def test_project_data_root_is_not_a_workspace_mount(tmp_path: Path) -> None:
    async with Context() as ctx:
        fibers = await mount_builtin_units(ctx, _config(tmp_path), profile="full")
        assert "workspace" in fibers
        project = ProjectRecord.model_validate(
            _data(await bridge_command(ctx, "project_create", {"name": "plain project"}))["project"]
        )
        paths = ProjectPaths.from_locator(project.project_root_locator)
        paths.validate_owner(project.project_id)
        workspaces = ctx.get("workspace_manager")
        assert workspaces.project_workspace_roots(project) == {}
        assert not project.workspaces


async def test_project_mounts_migrate_with_former_ids_and_survive_restart(tmp_path: Path) -> None:
    config = _config(tmp_path)
    work = tmp_path / "checkout"
    work.mkdir()
    file = work / "readme.txt"
    file.write_text("workspace data", encoding="utf-8")
    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        workspaces = ctx.get("workspace_manager")
        workspace = await workspaces.register_workspace(path_to_locator(str(work)))
        workspace_id = workspace.record.workspace_id
        old = make_project_record(
            name="legacy", project_root_locator=path_to_locator(str(tmp_path / "internal"))
        )
        paths = ProjectPaths.from_locator(old.project_root_locator)
        paths.initialize(old.project_id)
        mount = WorkspaceMount(workspace_id=workspace_id, role="source", default_for_agents=True)
        store = ctx.get("project_store")
        await store.upsert(old.model_copy(update={"workspaces": [mount], "shell_cwd": str(work)}))
        assert workspaces.project_workspaces.read(paths, old.project_id) is None

    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        overlap = await bridge_command(
            ctx,
            "project_create",
            {"name": "overlap", "project_root_locator": str(work)},
        )
        assert not overlap["success"]
        assert "overlaps a writable Workspace" in overlap["error"]

        workspaces = ctx.get("workspace_manager")
        project = _data(await bridge_command(ctx, "project_get", {"project_id": old.project_id}))[
            "project"
        ]
        scoped = workspaces.project_workspaces.read(paths, old.project_id)
        assert scoped is not None
        assert len(scoped.mounts) == 1
        assert scoped.mounts[0].workspace_id == workspace_id
        assert scoped.mounts[0].locator == path_to_locator(str(work))
        assert project["workspaces"] == [mount.model_dump()]
        assert project["shell_cwd"] == str(work)
        manager = ctx.get("project_manager")
        assert await manager.migrate_legacy_project_workspaces() == 0

        removed = _data(
            await bridge_command(
                ctx,
                "project_delete",
                {"project_id": old.project_id, "expected_version": project["version"]},
            )
        )
        assert removed["storage_purged"]
        assert not paths.root.exists()
        assert file.read_text(encoding="utf-8") == "workspace data"


async def test_workspace_override_is_bound_to_the_current_run(tmp_path: Path) -> None:
    from ghrah.ability.access import GrantPolicy
    from ghrah.protocol.views.core import AgentAssemblySpec

    config = _config(tmp_path)
    config.ability_grant_policy = GrantPolicy()
    work = tmp_path / "workspace" / "checkout"
    (work / "nested").mkdir(parents=True)
    config.ability = AbilityConfig(filesystem_roots=(str(work),))
    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        project = _data(
            await bridge_command(
                ctx,
                "project_create",
                {"name": "work", "writable_workspaces": [{"locator": str(work)}]},
            )
        )["project"]
        project_id = project["project_id"]
        handle = ctx.get("core_cluster_registry").get_handle(project_id)
        spec = AgentAssemblySpec.model_validate(
            {
                "name": "directory",
                "config": {
                    "model": {"endpoint_name": "test"},
                    "prompt": {"system_prompt": "Directory test"},
                    "limits": {"max_iterations": 1, "communication_timeout": 10},
                },
                "members": [{"member": "ghrah.fs.read_file"}],
            }
        )
        created = await handle.create_assembly(spec)
        await ctx.get("project_manager").adopt_existing_agents(project_id)
        app = ctx.get("observer_endpoint").app
        url = f"/api/v1/projects/{project_id}/agents/{created.agent_id}/config"
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            initial = await client.get(url)
            assert initial.status_code == 200, initial.text
            state = initial.json()["workspace"]
            assert state["current"] == state["next_start"] == str(work)
            assert state["override"] is None and state["revision"] == 0

            explain = {
                "tool_name": "read_file",
                "arguments": {"file_path": "../visible"},
            }
            trial = await client.post(url + "/permission/explain", json=explain)
            assert trial.status_code == 200, trial.text
            assert trial.json()["decision"] == "deny"

            change = {
                "kind": "workspace",
                "expected_revision": 0,
                "override": {
                    "workspace_id": project["workspaces"][0]["workspace_id"],
                    "subpath": "nested",
                },
            }
            updated = await client.patch(url, json=change)
            assert updated.status_code == 200, updated.text
            state = updated.json()["workspace"]
            assert state["revision"] == 1
            assert state["current"] == str(work)
            assert state["next_start"] == str(work / "nested")
            trial = await client.post(url + "/permission/explain", json=explain)
            assert trial.status_code == 200 and trial.json()["decision"] == "deny", trial.text
            assert (await client.patch(url, json=change)).status_code == 409

            await handle.stop_assembly(created.agent_id)
            stopped = (await client.get(url)).json()["workspace"]
            assert stopped["current"] is None
            assert stopped["next_start"] == str(work / "nested")

            restarted = await handle.start_assembly(created.agent_id)
            assert restarted.incarnation_id != created.incarnation_id
            online = (await client.get(url)).json()["workspace"]
            assert online["current"] == str(work / "nested")
            trial = await client.post(url + "/permission/explain", json=explain)
            assert trial.status_code == 200 and trial.json()["decision"] != "deny", trial.text

            cleared = await client.patch(
                url, json={"kind": "workspace", "expected_revision": 1, "override": None}
            )
            assert cleared.status_code == 200, cleared.text
            assert cleared.json()["workspace"]["current"] == str(work / "nested")
            assert cleared.json()["workspace"]["next_start"] == str(work)


async def test_admin_added_ability_grants_survive_agent_restart(tmp_path: Path) -> None:
    from ghrah.ability.access import GrantPolicy
    from ghrah.protocol.views.core import AgentAssemblySpec

    config = _config(tmp_path)
    config.ability_grant_policy = GrantPolicy()
    work = tmp_path / "checkout"
    work.mkdir()
    config.ability = AbilityConfig(
        install_root=str(tmp_path / "ability-packages"), filesystem_roots=(str(work),)
    )

    def spec(name: str, *members: str) -> AgentAssemblySpec:
        return AgentAssemblySpec.model_validate(
            {
                "name": name,
                "config": {
                    "model": {"endpoint_name": "test"},
                    "prompt": {"system_prompt": "Ability grants test"},
                    "limits": {"max_iterations": 1, "communication_timeout": 10},
                },
                "members": [{"member": member} for member in members],
            }
        )

    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        project = _data(
            await bridge_command(
                ctx,
                "project_create",
                {"name": "grant-restart", "writable_workspaces": [{"locator": str(work)}]},
            )
        )["project"]
        project_id = project["project_id"]
        handle = ctx.get("core_cluster_registry").get_handle(project_id)
        await handle.create_assembly(
            spec("seed", "ghrah.fs.read_file", "ghrah.cluster.query_agents")
        )
        target = await handle.create_assembly(spec("target", "ghrah.core.session_info"))
        await ctx.get("project_manager").adopt_existing_agents(project_id)
        transport = httpx2.ASGITransport(app=ctx.get("observer_endpoint").app)
        url = f"/api/v1/projects/{project_id}/agents/{target.agent_id}"
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(f"{url}/ability-package-groups")
            assert response.status_code == 200, response.text
            groups = {group["name"]: group for group in response.json()["groups"]}
            admin_url = f"{url}/ability-admin"
            initial = await client.get(admin_url)
            assert initial.status_code == 200, initial.text
            revision = initial.json()["revision"]
            added = {"fs": "read_file", "cluster": "query_agents"}
            for alias, member in added.items():
                instance_id = next(
                    version["project"]["instance_id"]
                    for version in groups[alias]["versions"]
                    if version["project"] and version["project"]["selected"]
                )
                result = await client.put(
                    f"{url}/ability-tree/grants/{alias}",
                    json={
                        "alias": alias,
                        "instance_id": instance_id,
                        "members": [member],
                        "allowed_roots": [],
                        "expected_revision": revision,
                    },
                )
                assert result.status_code == 200, result.text
                revision = result.json()["revision"]

            saved = (await client.get(admin_url)).json()
            saved_grants = {
                grant["alias"]: grant for grant in saved["grants"] if grant["alias"] in added
            }
            assert set(saved_grants) == set(added)
            assert saved_grants["fs"]["roots"] == [str(work)]
            assert all(grant["source"] == "admin" for grant in saved_grants.values())
            assert not any(tool["alias"] in added for tool in saved["bound_tools"])

            await handle.stop_assembly(target.agent_id)
            restarted = await handle.start_assembly(target.agent_id)
            assert restarted.incarnation_id != target.incarnation_id

            current = (await client.get(admin_url)).json()
            assert {
                grant["alias"]: grant for grant in current["grants"] if grant["alias"] in added
            } == saved_grants
            assert {
                tool["alias"]: tool["member"]
                for tool in current["bound_tools"]
                if tool["alias"] in added
            } == added
            assert set(added.values()) <= set(current["surface"]["current_runtime"])

            revoked = await client.delete(
                f"{url}/ability-tree/grants/cluster",
                params={"expected_revision": current["revision"]},
            )
            assert revoked.status_code == 200, revoked.text
            await handle.stop_assembly(target.agent_id)
            await handle.start_assembly(target.agent_id)
            final = (await client.get(admin_url)).json()
            assert {grant["alias"] for grant in final["grants"]} == {"core", "fs"}
            assert "cluster" not in {tool["alias"] for tool in final["bound_tools"]}
