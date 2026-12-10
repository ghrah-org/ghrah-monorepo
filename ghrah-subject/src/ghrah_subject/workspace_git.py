# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
# SPDX-License-Identifier: Apache-2.0

"""用当前 Project Workspace 读授权校验只读 Git 提交。"""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .agent_access import ProjectAgentAccess
from .linux_sandbox import execute_linux_shell, prepare_mounts
from .storage import SubjectError
from .validation import resource_id
from .workspace_runs import Scope, WorkspaceRuns

CHECK_GIT = "check_git_evidence"
CONFIRM_GIT = "confirm_git_evidence"
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


@dataclass(frozen=True, slots=True)
class GitReference:
    """一个 Workspace 内的完整 Git 提交号。"""

    workspace_id: str
    commit_id: str


def _references(raw: object) -> list[GitReference]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
        raise SubjectError("INVALID_ARGUMENT", "Git 证据须包含 1 至 8 条提交引用")
    result = []
    for item in raw:
        if not isinstance(item, dict) or item.keys() != {"workspace_id", "commit_id"}:
            raise SubjectError("INVALID_ARGUMENT", "Git 证据须包含 Workspace ID 和完整提交 ID")
        commit = item["commit_id"]
        if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
            raise SubjectError("INVALID_ARGUMENT", "Git 证据须使用完整提交 ID")
        result.append(GitReference(resource_id(item["workspace_id"]), commit))
    if len(set(result)) != len(result):
        raise SubjectError("INVALID_ARGUMENT", "Git 证据引用须唯一")
    return result


async def check_commits(
    scope: Scope, root: Path, commits: list[str], *, directory_identity: tuple[int, int]
) -> bool:
    """在只挂载此工作树的沙箱中查找真实 Git 提交对象。"""
    mounts = prepare_mounts(str(root), (str(root),), (), tuple(map(str, scope.excluded)))
    info = root / ".git" / "objects" / "info"
    if not info.is_dir() or info.resolve() != info:
        return False
    algorithm = "sha1" if len(commits[0]) == 40 else "sha256"
    # 输入在边界已限制为十六进制。临时裸库隔离 Git 配置和外部元数据。
    requested = " ".join(commits)
    script = f"""
set -eu
objects="$PWD/.git/objects"
for entry in .git "$objects"; do
    if ! test -d "$entry" || test -L "$entry"; then exit 3; fi
done
if test -e .git/commondir || test -L .git/commondir; then exit 3; fi
links=$(find "$objects" -type l -print -quit)
test -z "$links"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
export GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1
git init --quiet --bare --template= --object-format={algorithm} /tmp/evidence.git
export GIT_OBJECT_DIRECTORY="$objects"
cd /tmp/evidence.git
for commit in {requested}; do
    test "$(git cat-file -t "$commit")" = commit
    actual=$(git cat-file commit "$commit" | git hash-object -t commit --stdin)
    test "$actual" = "$commit"
done
"""
    result = await execute_linux_shell(
        script,
        mounts,
        timeout=2,
        max_output_bytes=1024,
        expected_dirs={root: directory_identity},
        private_directories=(info,),
    )
    if not result.started or result.timed_out:
        raise SubjectError("GIT_CHECK_UNAVAILABLE", "Git 提交校验未能在 Workspace 沙箱内完成")
    return result.exit_code == 0


class WorkspaceGitEvidence:
    """接入同一项目和实例的 Git 校验与写入前复核。"""

    def __init__(self, agents: ProjectAgentAccess, runs: WorkspaceRuns) -> None:
        self._agents = agents
        self._runs = runs

    async def invoke(self, project_id: str, action: str, arguments: dict) -> dict:
        """返回可持久化的校验结论及授权修订，文件位置留在 Project。"""
        if not isinstance(arguments, dict) or arguments.keys() != {"caller_domain_id", "commits"}:
            raise SubjectError("INVALID_ARGUMENT", "Git 校验须包含调用进程域与提交引用")
        membership = self._agents.resolve(
            project_id, {"caller_domain_id": arguments["caller_domain_id"]}
        )
        references = _references(arguments["commits"])
        ids = tuple(sorted({reference.workspace_id for reference in references}))
        scope, roots = self._runs.git_roots(**membership, workspace_ids=ids)
        identities = {}
        try:
            for root in roots.values():
                stat = root.stat()
                identities[root] = (stat.st_dev, stat.st_ino)
        except OSError as exc:
            raise SubjectError("ACCESS_DENIED", "Workspace 工作树已不可用") from exc
        locations = [(key, str(root), *identities[root]) for key, root in roots.items()]
        response = {
            **membership,
            "workspace_revision": scope.revision,
            "scope_digest": hashlib.sha256(json.dumps(locations).encode()).hexdigest(),
        }
        if action == CONFIRM_GIT:
            return response
        groups: dict[tuple[str, int], list[str]] = {}
        for reference in references:
            groups.setdefault((reference.workspace_id, len(reference.commit_id)), []).append(
                reference.commit_id
            )
        try:
            async with asyncio.timeout(3):
                for (workspace_id, _), commits in groups.items():
                    root = roots[workspace_id]
                    if not await check_commits(
                        scope, root, commits, directory_identity=identities[root]
                    ):
                        return {**response, "passed": False}
        except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
            raise SubjectError(
                "GIT_CHECK_UNAVAILABLE", "无法在 Workspace 范围内校验 Git 提交"
            ) from exc
        return {**response, "passed": True}
