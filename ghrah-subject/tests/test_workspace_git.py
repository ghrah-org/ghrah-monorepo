"""校验提交对象的真实来源和沙箱读边界。"""

import subprocess

import pytest
from ghrah_subject.linux_sandbox import MountChangedError
from ghrah_subject.projects import Projects
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.workspace_git import check_commits
from ghrah_subject.workspace_runs import Scope, WorkspaceRuns
from ghrah_subject.workspaces import Workspaces


def commit(root) -> str:
    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            root,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.test",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            root.name,
        ],
        check=True,
    )
    return subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()


async def test_git_checker_reads_local_objects_and_ignores_outside_alternates(tmp_path):
    local, foreign = tmp_path / "repo", tmp_path / "foreign"
    commit_id, other = commit(local), commit(foreign)
    alternates = local / ".git/objects/info/alternates"
    alternates.write_text(str(foreign / ".git/objects") + "\n", encoding="utf-8")
    scope = Scope(local, (local,), (), (foreign,), 1)
    stat = local.stat()
    identity = (stat.st_dev, stat.st_ino)
    assert await check_commits(scope, local, [commit_id], directory_identity=identity)
    assert not await check_commits(scope, local, [other], directory_identity=identity)
    alternates.unlink()
    subprocess.run(["git", "-C", local, "gc", "--quiet"], check=True)
    assert await check_commits(scope, local, [commit_id], directory_identity=identity)
    with pytest.raises(MountChangedError):
        await check_commits(scope, local, [commit_id], directory_identity=(stat.st_dev, -1))


def test_git_roots_follow_configured_project_storage_and_current_grant(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    project_data = tmp_path / "project-data"
    with open_database(tmp_path / "subject" / "project.sqlite3") as db:
        project_id = (
            Projects(db).create("init", request_id="project", name="项目").value["project_id"]
        )
        workspaces = Workspaces(db, project_data_root=project_data)
        mounted = workspaces.attach(
            "init",
            project_id=project_id,
            expected_revision=0,
            request_id="git",
            name="Git",
            path=str(repo),
        ).value
        runs = WorkspaceRuns(workspaces)
        agent = {"project_id": project_id, "agent_id": "a" * 32}
        config = runs.configure(
            **agent,
            expected_revision=mounted["revision"],
            override=None,
            read_roots=[str(repo)],
            write_roots=[],
        ).value
        binding = {**agent, "instance_id": "1" * 32}
        runs.start("init", **binding)
        workspace_ids = (mounted["workspace_id"],)
        scope, roots = runs.git_roots(**binding, workspace_ids=workspace_ids)
        assert scope.revision == config["revision"]
        assert roots == {mounted["workspace_id"]: repo}

        runs.configure(
            **agent,
            expected_revision=config["revision"],
            override=None,
            read_roots=[],
            write_roots=[],
        )
        with pytest.raises(SubjectError) as denied:
            runs.git_roots(**binding, workspace_ids=workspace_ids)
        assert denied.value.code == "ACCESS_DENIED"
