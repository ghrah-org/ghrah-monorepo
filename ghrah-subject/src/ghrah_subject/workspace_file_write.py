"""在同一个受信 Workspace 绑定内试算并执行经批准的文件写入。"""

import errno
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from time import time

from ghrah.legacy.agents.entity.tool_approval import DirectPlan
from ghrah.legacy.errors import CoreError
from ghrah_kernel.provider import ProviderFault, ProviderResult

from . import fs_paths
from .fs_tools import WorkspaceFileScope

# 指纹格式改变后，旧计划的批准失效。
_PLAN_VERSION = 4


def _file_identity(info: os.stat_result | None) -> tuple | None:
    if info is None:
        return None
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@contextmanager
def _directory(
    stack: ExitStack, parent: int, segments: tuple[str, ...]
) -> Iterator[tuple[int, tuple[str, ...], list[tuple[int, int]]]]:
    identities = []
    info = os.fstat(parent)
    identities.append((info.st_dev, info.st_ino))
    for position, name in enumerate(segments):
        try:
            child = os.open(name, fs_paths.DIRECTORY, dir_fd=parent)
        except FileNotFoundError:
            yield parent, segments[position:], identities
            return
        stack.callback(os.close, child)
        parent = child
        info = os.fstat(parent)
        identities.append((info.st_dev, info.st_ino))
    yield parent, (), identities


def file_write(
    scope: WorkspaceFileScope,
    arguments: dict,
    *,
    approval: tuple[str, int] | DirectPlan | None = None,
    ruling: bool = False,
) -> ProviderResult:
    """复核当前路径、内容和授权，在批准仍有效时原子发布文件。"""
    created: list[tuple[int, str]] = []
    with ExitStack() as stack:
        try:
            return _write(stack, created, scope, arguments, approval, ruling)
        except (CoreError, LookupError, ValueError, OSError) as exc:
            for parent, name in reversed(created):
                try:
                    os.rmdir(name, dir_fd=parent)
                except OSError as cleanup:
                    raise ProviderFault(
                        "TOOL_EFFECT_UNKNOWN", "无法确认写入目录是否已回收"
                    ) from cleanup
            if isinstance(exc, CoreError):
                raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
            if isinstance(exc, OSError):
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise ProviderFault(
                        "ACCESS_DENIED", "路径包含链接或非目录", effect="NO_EFFECT"
                    ) from exc
                # 系统调用失败后，跨文件系统或远程挂载的结果可能不可判定。
                if approval is not None:
                    raise ProviderFault("TOOL_EFFECT_UNKNOWN", "无法确认文件写入结果") from exc
                raise ProviderFault("TOOL_FAILED", "无法核验文件路径", effect="NO_EFFECT") from exc
            raise ProviderFault("INVALID_ARGUMENT", "文件编码无效", effect="NO_EFFECT") from exc


def _write(
    stack: ExitStack,
    created: list[tuple[int, str]],
    scope: WorkspaceFileScope,
    arguments: dict,
    approval: tuple[str, int] | DirectPlan | None,
    ruling: bool,
) -> ProviderResult:
    if not isinstance(arguments, dict):
        raise CoreError("INVALID_ARGUMENT", "写入参数无效")
    path, content = arguments.get("file_path"), arguments.get("content")
    encoding, create = arguments.get("encoding", "utf-8"), arguments.get("create_dirs", True)
    if (
        arguments.keys() - {"file_path", "content", "encoding", "create_dirs"}
        or not all(isinstance(value, str) for value in (path, content, encoding))
        or type(create) is not bool
    ):
        raise CoreError("INVALID_ARGUMENT", "写入参数无效")
    value = content.encode(encoding)
    if len(value) > fs_paths.MAX_FILE_BYTES:
        raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "文件超过写入上限")
    root, (target,) = scope.select(arguments, ("file_path",), write=True)
    *parents, name = fs_paths.parts(root, target, file=True)
    root_fd = stack.enter_context(fs_paths.directory(root, ()))
    parent, missing, identities = stack.enter_context(_directory(stack, root_fd, tuple(parents)))
    if missing and not create:
        raise CoreError("WORKSPACE_PLAN_CHANGED" if approval else "TOOL_FAILED", "目标目录不存在")
    previous = None if missing else _file_identity(fs_paths.regular(parent, name, missing_ok=True))
    plan = {
        "file_path": target,
        "bytes": len(value),
        "overwrite": previous is not None,
    }
    fingerprint = (
        _PLAN_VERSION,
        scope.workspace,
        plan,
        str(scope.cwd),
        str(root),
        tuple(map(str, scope.write)),
        hashlib.sha256(value).hexdigest(),
        create,
        identities,
        missing,
        previous,
    )
    plan_id = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
    can_create = scope.direct_create and previous is None and not missing
    if approval is None:
        preview = {
            **plan,
            "plan_id": plan_id,
            "preview": content[:240],
            "truncated": len(content) > 240,
        }
        if not ruling:
            return ProviderResult(preview, "NO_EFFECT")
        if can_create:
            return ProviderResult({"decision": "ALLOW", "plan_id": plan_id}, "NO_EFFECT")
        reason = "该挂载新建文件需要确认"
        if previous is not None:
            reason = "覆盖已有文件需要确认"
        elif missing:
            reason = "创建缺失的父目录需要确认"
        return ProviderResult(
            {"decision": "DENY", "requestable": True, "reason": reason, "plan": preview},
            "NO_EFFECT",
        )
    if isinstance(approval, DirectPlan):
        if not can_create:
            raise CoreError("WORKSPACE_PLAN_CHANGED", "当前操作不再允许直接新建")
        expected, expires_at = approval.plan_id, None
    else:
        expected, expires_at = approval
    if plan_id != expected:
        raise CoreError("WORKSPACE_PLAN_CHANGED", "Workspace 写入计划已改变")

    if expires_at is not None and expires_at <= time():
        raise CoreError("APPROVAL_EXPIRED", "写入审批已经到期")
    for segment in missing:
        try:
            os.mkdir(segment, dir_fd=parent)
        except FileExistsError as exc:
            raise CoreError("WORKSPACE_PLAN_CHANGED", "目标目录已改变") from exc
        created.append((parent, segment))
        parent = os.open(segment, fs_paths.DIRECTORY, dir_fd=parent)
        stack.callback(os.close, parent)

    def guard(current: os.stat_result | None) -> None:
        try:
            with fs_paths.directory(root, tuple(parents)) as current_parent:
                if not os.path.samestat(os.fstat(parent), os.fstat(current_parent)):
                    raise CoreError("WORKSPACE_PLAN_CHANGED", "目标目录已改变")
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise CoreError("WORKSPACE_PLAN_CHANGED", "目标目录已改变") from exc
        if _file_identity(current) != previous:
            raise CoreError("WORKSPACE_PLAN_CHANGED", "目标文件已改变")
        if expires_at is not None and expires_at <= time():
            raise CoreError("APPROVAL_EXPIRED", "写入审批已经到期")

    fs_paths.write(parent, name, value, guard=guard)
    return ProviderResult({"file_path": target, "bytes_written": len(value)}, "EFFECT_OCCURRED")
