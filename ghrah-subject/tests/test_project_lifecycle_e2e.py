# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Project archive/restore Root freeze integration across Subject restarts."""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
from itertools import count
from pathlib import Path
from typing import Any

import httpx2
import pytest
from ouroboros import Context  # type: ignore[import-untyped]

from ghrah.subject.config import (
    AbilityConfig,
    ProjectConfig,
    SandboxUnitConfig,
    SubjectConfig,
    TaskStoreConfig,
)
from ghrah.subject.project.models import ProjectRecord, WorkspaceMount, make_project_record
from ghrah.subject.project.paths import ProjectPaths
from ghrah.subject.runtime.ouroboros_bridge import bridge_command
from ghrah.subject.units import mount_builtin_units
from ghrah.subject.workspace.locator import path_to_locator


def _config(tmp_path: Path, *, sandbox: SandboxUnitConfig | None = None) -> SubjectConfig:
    return SubjectConfig(
        workspace_root=str(tmp_path / "workspace"),
        db_path=str(tmp_path / "subject.db"),
        manifest_root=str(tmp_path / "manifests"),
        sandbox_slice=sandbox,
        taskstore_slice=TaskStoreConfig(db_path=str(tmp_path / "taskstore.sqlite3")),
        project_slice=ProjectConfig(
            default_root_locator_template=str(tmp_path / "projects/{project_id}")
        ),
    )


def _data(result: dict[str, Any]) -> dict[str, Any]:
    assert result["success"], result
    return result["data"]


def test_permission_authority_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GHRAH_SUBJECT_PERMISSION_AUTHORITY", raising=False)
    assert SubjectConfig.from_env().ability.permission_authority == "legacy"
    monkeypatch.setenv("GHRAH_SUBJECT_PERMISSION_AUTHORITY", "invalid")
    with pytest.raises(ValueError, match="ability.permission_authority"):
        SubjectConfig.from_env()


def test_shell_backend_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GHRAH_SUBJECT_SHELL_BACKEND", raising=False)
    assert SubjectConfig.from_env().sandbox.shell_backend == "native"
    monkeypatch.setenv("GHRAH_SUBJECT_SHELL_BACKEND", "bubblewrap")
    assert SubjectConfig.from_env().sandbox.shell_backend == "bubblewrap"
    monkeypatch.setenv("GHRAH_SUBJECT_SHELL_RUNTIME_ROOTS", '["/opt/toolchain"]')
    assert SubjectConfig.from_env().sandbox.shell_runtime_roots == ("/opt/toolchain",)
    monkeypatch.setenv("GHRAH_SUBJECT_SHELL_BACKEND", "invalid")
    with pytest.raises(ValueError, match="sandbox.shell_backend"):
        SubjectConfig.from_env()


async def test_linux_shell_uses_project_mounts_and_never_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghrah.ability.access import GrantPolicy
    from ghrah.protocol.views.core import AgentAssemblySpec

    from ghrah.subject.sandbox import linux
    from ghrah.subject.sandbox.executor import SandboxExecutor

    workspace = tmp_path / "workspace"
    work = workspace / "checkout"
    other = workspace / "other"
    for directory in (work, other):
        directory.mkdir(parents=True)
        (directory / "marker").write_text(directory.name)
    config = _config(
        tmp_path,
        sandbox=SandboxUnitConfig(workspace_root=str(workspace), shell_backend="bubblewrap"),
    )
    config.ability = AbilityConfig(
        install_root=str(tmp_path / "abilities"),
        filesystem_roots=(str(workspace),),
    )
    config.ability_grant_policy = GrantPolicy()

    async with Context() as ctx:
        await mount_builtin_units(ctx, config, profile="full")
        project = _data(
            await bridge_command(
                ctx,
                "project_create",
                {"name": "pilot", "writable_workspaces": [{"locator": str(work)}]},
            )
        )["project"]
        registry = ctx.get("core_cluster_registry")
        handle = registry.get_handle(project["project_id"])
        await handle.create_assembly(
            AgentAssemblySpec.model_validate(
                {
                    "name": "pilot",
                    "config": {
                        "model": {"endpoint_name": "test"},
                        "prompt": {"system_prompt": "Shell pilot"},
                        "limits": {"max_iterations": 1, "communication_timeout": 10},
                    },
                    "members": [{"member": "ghrah.shell.execute_command"}],
                }
            )
        )
        port = registry.port_for(project["project_id"])
        calls = count()

        async def invoke(command: str, **args: str) -> dict[str, Any]:
            async with asyncio.timeout(5):
                result = await port.dispatch_command(
                    "execute_ability",
                    {
                        "agent_name": "pilot",
                        "ability_name": "execute_command",
                        "request_id": f"linux-shell-{next(calls)}",
                        "tool_args": {"command": command, **args},
                    },
                )
            assert result is not None
            return _data(result)

        execute_shell = SandboxExecutor.execute_shell
        received = []

        async def capture(self, command, cwd, read_roots, excluded, *, write_roots=()):
            received.append((command, cwd, read_roots))
            return await execute_shell(
                self, command, cwd, read_roots, excluded, write_roots=write_roots
            )

        monkeypatch.setattr(SandboxExecutor, "execute_shell", capture)
        result = await invoke("cat marker | cat")
        assert received == [("cat marker | cat", str(work), (str(work),))], json.dumps(result)
        if result["success"]:
            assert result["result"]["stdout"] == "checkout"
            other_result = await invoke(f"cat {shlex.quote(str(other / 'marker'))}")
            assert not other_result["success"]
            assert "No such file" in other_result["result"]["stderr"]
        else:
            assert any(
                reason in result["result"]["error"]
                for reason in (
                    "requires Bubblewrap",
                    "requires libseccomp",
                    "loopback: Failed to create NETLINK_ROUTE socket",
                    "No permissions to create a new namespace",
                    "Creating new namespace failed: Operation not permitted",
                )
            ), result

        outside = await invoke("pwd", working_dir=str(other))
        assert not outside["success"]
        if linux.sys.platform == "linux" and linux.shutil.which("bwrap", path=linux.os.defpath):
            assert "outside its read roots" in outside["result"]["error"]

        real_which = linux.shutil.which
        monkeypatch.setattr(
            linux.shutil,
            "which",
            lambda name, *args, **kwargs: (
                None if name == "bwrap" else real_which(name, *args, **kwargs)
            ),
        )
        result = await invoke("pwd")
        assert not result["success"]
        assert "requires Bubblewrap" in result["result"]["error"]


async def test_permission_authority_cutover_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from ghrah.ability.access import GrantPolicy
    from ghrah.protocol.views.core import AgentAssemblySpec

    work = tmp_path / "workspace" / "checkout"
    work.mkdir(parents=True)
    (work / "readme.txt").write_text("pilot data", encoding="utf-8")
    monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_FILESYSTEM_ROOTS", json.dumps([str(work)]))
    monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_INSTALL_ROOT", str(tmp_path / "abilities"))
    caplog.set_level(logging.INFO, logger="ghrah.ability.permissions.authority.shadow")
    project = None
    agent_id = None
    run_ids = set()
    approval_counts = []

    for phase, mode in enumerate(("legacy", "shadow", "v2", "legacy")):
        monkeypatch.setenv("GHRAH_SUBJECT_PERMISSION_AUTHORITY", mode)
        config = _config(tmp_path)
        config.ability = SubjectConfig.from_env().ability
        config.ability_grant_policy = GrantPolicy()
        async with Context() as ctx:
            await mount_builtin_units(ctx, config, profile="full")
            registry = ctx.get("core_cluster_registry")
            if project is None:
                project = _data(
                    await bridge_command(
                        ctx,
                        "project_create",
                        {"name": "pilot", "writable_workspaces": [{"locator": str(work)}]},
                    )
                )["project"]
                project_id = project["project_id"]
                handle = registry.get_handle(project_id)
                started = await handle.create_assembly(
                    AgentAssemblySpec.model_validate(
                        {
                            "name": "pilot",
                            "config": {
                                "model": {"endpoint_name": "test"},
                                "prompt": {"system_prompt": "Permission pilot"},
                                "limits": {"max_iterations": 1, "communication_timeout": 10},
                            },
                            "members": [
                                {"member": "ghrah.fs.read_file"},
                                {"member": "ghrah.fs.write_file"},
                                {"member": "ghrah.shell.execute_command"},
                            ],
                        }
                    )
                )
                agent_id = started.agent_id
                await ctx.get("project_manager").adopt_existing_agents(project_id)
            else:
                assert agent_id is not None
                handle = await registry.ensure_cluster(
                    project_id,
                    project_id=project_id,
                    project_root_locator=project["project_root_locator"],
                )
                started = await handle.start_assembly(agent_id)
            run_ids.add(started.incarnation_id)
            port = registry.port_for(project_id)
            approvals = 0
            calls = count()

            async def pending_requests() -> list[dict[str, Any]]:
                response = await client.get(url.removesuffix("/config") + "/hitl/pending")
                assert response.status_code == 200, response.text
                return response.json()["items"]

            async def invoke(
                name: str, arguments: dict[str, Any], *, approve: bool | None = None
            ) -> dict[str, Any]:
                nonlocal approvals
                async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                    task = tasks.create_task(
                        port.dispatch_command(
                            "execute_ability",
                            {
                                "agent_name": "pilot",
                                "ability_name": name,
                                "request_id": f"pilot-{phase}-{next(calls)}",
                                "tool_args": arguments,
                            },
                        )
                    )
                    if approve is not None:
                        while not (pending := await pending_requests()):
                            assert not task.done(), task.result() if task.done() else None
                            await asyncio.sleep(0.002)
                        assert len(pending) == 1
                        approvals += 1
                        response = await bridge_command(
                            ctx,
                            "hitl_response",
                            {"promise_id": pending[0]["promise_id"], "approved": approve},
                        )
                        assert response["success"], response
                assert not await pending_requests()
                result = task.result()
                assert result is not None
                return _data(result)

            app = ctx.get("observer_endpoint").app
            url = f"/api/v1/projects/{project_id}/agents/{agent_id}/config"
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
                detail = await client.get(url)
                assert detail.status_code == 200, detail.text
                permission = detail.json()["config"]["permission"]
                assert permission["authority_mode"] == mode
                saved = permission["saved_policy"]
                if phase == 3:
                    assert saved["revision"] == 4
                    assert saved["policy"]["default"] == "deny"
                else:
                    assert saved["policy"] is None and saved["revision"] == 0
                effective = permission["effective"]
                assert effective["mode"] == "normal"
                assert effective["ceiling"] == [str(work)]
                assert any(scope["effective"] == [str(work)] for scope in effective["scopes"])

                read = await invoke("read_file", {"file_path": "readme.txt"})
                assert read["success"], read
                assert read["result"]["content"] == "pilot data"
                shell = await invoke("execute_command", {"command": "pwd"})
                assert shell["success"], shell
                assert shell["result"]["stdout"].strip() == str(work)
                output = work / f"output-{phase}.txt"
                written = await invoke("write_file", {"file_path": output.name, "content": "pilot"})
                assert written["success"], written
                assert output.read_text(encoding="utf-8") == "pilot"
                command = {"command": "expr 7 + 2"}
                denied = await invoke("execute_command", command, approve=False)
                assert not denied["success"] and denied["result"]["hitl_rejected"], denied
                approved = await invoke("execute_command", command, approve=True)
                assert approved["success"] and approved["result"]["stdout"].strip() == "9"

                marker = work / f"marker-{phase}"
                shell_write = await invoke(
                    "execute_command",
                    {"command": f"touch {marker.name}"},
                    approve=None if mode == "v2" else True,
                )
                assert shell_write["success"] == marker.is_file() == (mode != "v2")
                if mode == "v2":
                    assert "Workspace write denied" in shell_write["error"]
                approval_counts.append(approvals)

                if mode == "shadow":
                    invalid = await invoke("read_file", {})
                    assert not invalid["success"], invalid

                if mode == "v2":
                    for revision, policy in enumerate(("read_only", "full_access")):
                        change = await client.patch(
                            url,
                            json={
                                "kind": "permission.replace",
                                "expected_revision": revision,
                                "policy": {"mode": policy},
                            },
                        )
                        assert change.status_code == 200, change.text
                        detail = await client.get(url)
                        assert detail.status_code == 200, detail.text
                        assert detail.json()["config"]["permission"]["effective"]["mode"] == policy
                        output = work / f"{policy}.txt"
                        result = await invoke(
                            "write_file", {"file_path": output.name, "content": policy}
                        )
                        assert result["success"] == output.exists() == (policy == "full_access")
                    result = await invoke("execute_command", command)
                    assert result["success"] and result["result"]["stdout"].strip() == "9"
                    unavailable = await port.dispatch_command(
                        "execute_ability",
                        {"agent_name": "pilot", "ability_name": "delete_file", "tool_args": {}},
                    )
                    assert unavailable is not None
                    assert not unavailable["success"], unavailable
                    reset = await client.patch(
                        url, json={"kind": "permission.reset", "expected_revision": 2}
                    )
                    assert reset.status_code == 200, reset.text
                    assert reset.json()["revision"] == 3
                    saved = await client.patch(
                        url,
                        json={
                            "kind": "permission.replace",
                            "expected_revision": 3,
                            "policy": {"default": "deny"},
                        },
                    )
                    assert saved.status_code == 200, saved.text
                    blocked = await invoke("read_file", {"file_path": "readme.txt"})
                    assert not blocked["success"] and "policy_revision=4" in blocked["error"]
            await handle.stop_assembly(agent_id)

    assert len(run_ids) == 4
    assert approval_counts == [3, 3, 2, 3]
    records = [
        json.loads(record.message.split(" ", 1)[1])
        for record in caplog.records
        if record.message.startswith("permission_authority.shadow.sample ")
    ]
    compared = [record for record in records if record["stage"] == "compared"]
    assert len(compared) == 6
    divergent = [record for record in compared if record["diverged"]]
    assert len(divergent) == 1
    assert divergent[0]["tool_call_id"] == "pilot-1-5"
    assert (divergent[0]["old_effect"], divergent[0]["new_effect"]) == ("ask", "deny")
    detail = next(
        json.loads(record.message.split(" ", 1)[1])
        for record in caplog.records
        if record.message.startswith("permission_authority.shadow.divergence ")
    )
    assert "Workspace write denied" in detail["reason"]
    assert all(record["identity"]["project_id"] == project_id for record in records)
    assert all(record["identity"]["agent"] == agent_id for record in records)
    assert len({record["identity"]["run"] for record in records}) == 1
    assert sorted(record["stage"] for record in records) == [
        "approval_resolved",
        "approval_resolved",
        "approval_resolved",
        "compared",
        "compared",
        "compared",
        "compared",
        "compared",
        "compared",
        "precheck_rejected",
    ]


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
