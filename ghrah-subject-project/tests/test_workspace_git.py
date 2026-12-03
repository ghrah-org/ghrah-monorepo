"""校验提交对象的真实来源和沙箱读边界。"""

import subprocess

from ghrah_subject_project.workspace_git import check_commits
from ghrah_subject_project.workspace_runs import Scope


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
    assert await check_commits(scope, local, [commit_id])
    assert not await check_commits(scope, local, [other])
    alternates.unlink()
    subprocess.run(["git", "-C", local, "gc", "--quiet"], check=True)
    assert await check_commits(scope, local, [commit_id])
