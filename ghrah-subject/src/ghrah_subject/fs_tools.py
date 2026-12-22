"""Subject 文件操作与 Workspace 授权范围。"""

import errno
import fnmatch
import json
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from time import monotonic

import regex
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.errors import CoreError

from . import fs_paths
from .fs_read_page import read_page
from .fs_search_page import search_page
from .workspace_ability import READONLY

type Arguments = dict[str, JsonValue]
MAX_ENTRIES = 10_000
PAGE_LIMIT = 100
RESULT_BYTES = 22_000


@dataclass(frozen=True, slots=True)
class WorkspaceFileScope:
    """当前运行实例的目录、挂载身份和有效文件授权。"""

    cwd: Path
    read: tuple[Path, ...]
    write: tuple[Path, ...]
    instance: tuple[str, ...] = ()
    workspace: tuple[str, ...] = ()
    read_only: bool = False
    direct_create: bool = False

    def select(
        self, arguments: Arguments, keys: tuple[str, ...], *, write: bool
    ) -> tuple[Path, tuple[str, ...]]:
        """按启动 cwd 解析，选取可涵盖所有入参的授权根。"""
        if any(not arguments[key] for key in keys):
            raise CoreError("INVALID_ARGUMENT", "文件路径无效")
        targets = tuple(self.cwd / arguments[key] for key in keys)
        if write and self.read_only:
            raise CoreError("ACCESS_DENIED", "当前 Workspace 挂载为只读")
        roots = self.write if write else self.read
        for root in sorted(roots, key=lambda path: -len(path.parts)):
            if all(target.is_relative_to(root) for target in targets):
                paths = tuple(
                    str(root.joinpath(*fs_paths.parts(root, str(target), file=write)))
                    for target in targets
                )
                return root, paths
        raise CoreError("ACCESS_DENIED", "路径超出当前 Workspace 文件授权")


def _read_file(root: Path, args: Arguments) -> JsonValue:
    path = fs_paths.parts(root, args["file_path"], file=True)
    with fs_paths.directory(root, path[:-1]) as fd:
        content = fs_paths.read(fd, path[-1]).decode(args.get("encoding", "utf-8"))
    offset, limit = args.get("offset", 0), args.get("limit", 0)
    lines = content.splitlines()
    result = {"file_path": str(root.joinpath(*path)), "total_lines": len(lines)}
    if offset or limit:
        window = lines[offset : offset + limit if limit else None]
        content = "\n".join(f"{index}: {line}" for index, line in enumerate(window, offset + 1))
        result.update(offset=offset, limit=limit)
    return {**result, "content": content}


def _entries(
    root: Path, parent: tuple[str, ...], recursive: bool, base: tuple[str, ...] = ()
) -> Iterator[dict]:
    with fs_paths.directory(root, parent + base) as fd, os.scandir(fd) as listing:
        ordered = sorted(islice(listing, MAX_ENTRIES + 1), key=lambda entry: entry.name)
        if len(ordered) > MAX_ENTRIES:
            raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "目录包含过多条目")
        for item in ordered:
            info = item.stat(follow_symlinks=False)
            is_dir, is_file = stat.S_ISDIR(info.st_mode), stat.S_ISREG(info.st_mode)
            if not is_dir and not is_file:
                continue
            path = (*base, item.name)
            yield {
                "name": item.name,
                "path": "/".join(path),
                "type": "directory" if is_dir else "file",
                "size": info.st_size if is_file else -1,
            }
            if is_dir and recursive:
                yield from _entries(root, parent, recursive, path)


def _list_directory(root: Path, args: Arguments) -> JsonValue:
    path = fs_paths.parts(root, args["dir_path"])
    offset = args.get("offset", 0)
    limit = min(args.get("limit", 0) or PAGE_LIMIT, PAGE_LIMIT)
    result = []
    remaining = RESULT_BYTES
    total = 0
    for index, entry in enumerate(_entries(root, path, args.get("recursive", False))):
        if index >= MAX_ENTRIES:
            raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "目录包含过多条目")
        if offset <= index < offset + limit:
            remaining -= _size(entry)
            if remaining >= 0:
                result.append(entry)
        total = index + 1
    next_offset = offset + len(result)
    return {
        "dir_path": str(root.joinpath(*path)),
        "total_entries": total,
        "entries": result,
        "offset": offset,
        "limit": limit,
        "truncated": next_offset < total,
        "next_offset": next_offset if next_offset < total else None,
    }


def _search_files(root: Path, args: Arguments) -> JsonValue:
    path = fs_paths.parts(root, args["path"])
    expression = regex.compile(args["pattern"], regex.IGNORECASE if args.get("ignore_case") else 0)
    include = args.get("include")
    limit = args.get("max_results", 50)
    context = args.get("context_lines", 0)
    matches = []
    found = 0
    byte_budget = 8 * fs_paths.MAX_FILE_BYTES
    remaining_output = RESULT_BYTES
    deadline = monotonic() + 2
    if root.joinpath(*path).is_dir():
        files = _search_paths(root, path, deadline)
    else:
        files = iter((path,))
    for file in files:
        if include and not fnmatch.fnmatchcase(file[-1], include):
            continue
        with fs_paths.directory(root, file[:-1]) as fd:
            data = fs_paths.read(fd, file[-1])
        byte_budget -= len(data) + 1
        if byte_budget <= 0:
            raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "搜索范围超过读取预算")
        if b"\0" in data:
            continue
        lines = data.decode("utf-8", errors="replace").splitlines()
        for index, line in enumerate(lines):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            if not expression.search(line, timeout=min(remaining, 0.05)):
                continue
            found += 1
            if len(matches) < limit:
                window = lines[max(0, index - context) : index + context + 1]
                match = {
                    "file": str(root.joinpath(*file)),
                    "line": index + 1,
                    "text": "\n".join(window)[:2048],
                }
                remaining_output -= _size(match)
                if remaining_output >= 0:
                    matches.append(match)
    return {
        "matches": matches,
        "total": found,
        "truncated": found > len(matches),
        "pattern": args["pattern"],
        "path": str(root.joinpath(*path)),
    }


def _size(value: dict) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) + 1


def _search_paths(root: Path, path: tuple[str, ...], deadline: float) -> Iterator[tuple[str, ...]]:
    for count, item in enumerate(_entries(root, path, True)):
        if count >= MAX_ENTRIES or monotonic() >= deadline:
            raise TimeoutError
        if item["type"] == "file":
            yield (*path, *item["path"].split("/"))


def _write_file(root: Path, args: Arguments) -> JsonValue:
    path = fs_paths.parts(root, args["file_path"], file=True)
    value = args["content"].encode(args.get("encoding", "utf-8"))
    with fs_paths.directory(root, path[:-1], create=args.get("create_dirs", True)) as fd:
        fs_paths.write(fd, path[-1], value)
    return {"file_path": str(root.joinpath(*path)), "bytes_written": len(value)}


def _edit_file(root: Path, args: Arguments) -> JsonValue:
    path = fs_paths.parts(root, args["file_path"], file=True)
    encoding = args.get("encoding", "utf-8")
    with fs_paths.directory(root, path[:-1]) as fd:
        content = fs_paths.read(fd, path[-1]).decode(encoding)
        if not args["old_str"] or content.count(args["old_str"]) != 1:
            raise CoreError("INVALID_ARGUMENT", "待替换文本必须恰好出现一次")
        value = content.replace(args["old_str"], args["new_str"], 1).encode(encoding)
        fs_paths.write(fd, path[-1], value)
    return {"file_path": str(root.joinpath(*path)), "replacements": 1}


def _delete_file(root: Path, args: Arguments) -> JsonValue:
    path = fs_paths.parts(root, args["file_path"], file=True)
    with fs_paths.directory(root, path[:-1]) as fd:
        fs_paths.regular(fd, path[-1])
        os.unlink(path[-1], dir_fd=fd)
    return {"file_path": str(root.joinpath(*path)), "deleted": True}


def _move_file(root: Path, args: Arguments) -> JsonValue:
    source = fs_paths.parts(root, args["source_path"], file=True)
    target = fs_paths.parts(root, args["destination_path"], file=True)
    with (
        fs_paths.directory(root, source[:-1]) as src,
        fs_paths.directory(root, target[:-1], create=args.get("create_dirs", True)) as dest,
    ):
        fs_paths.regular(src, source[-1])
        if args.get("overwrite"):
            fs_paths.regular(dest, target[-1], missing_ok=True)
            os.replace(source[-1], target[-1], src_dir_fd=src, dst_dir_fd=dest)
        else:
            os.link(source[-1], target[-1], src_dir_fd=src, dst_dir_fd=dest, follow_symlinks=False)
            try:
                os.unlink(source[-1], dir_fd=src)
            except OSError:
                os.unlink(target[-1], dir_fd=dest)
                raise
    return {
        "source_path": str(root.joinpath(*source)),
        "destination_path": str(root.joinpath(*target)),
    }


OPERATIONS = {
    "read_file": (_read_file, ("file_path",), False),
    "list_directory": (_list_directory, ("dir_path",), False),
    "search_files": (_search_files, ("path",), False),
    "write_file": (_write_file, ("file_path",), True),
    "edit_file": (_edit_file, ("file_path",), True),
    "delete_file": (_delete_file, ("file_path",), True),
    "move_file": (_move_file, ("source_path", "destination_path"), True),
}


def read(
    scope: WorkspaceFileScope, member: str, arguments: Arguments, *, paged: bool = False
) -> JsonValue:
    """用本次调用的 Workspace 授权执行只读 Operation。"""
    if member not in READONLY:
        raise CoreError("ACCESS_DENIED", "文件成员未获只读发布")
    operation, keys, _ = OPERATIONS[member]
    try:
        root, paths = scope.select(arguments, keys, write=False)
        resolved = arguments | dict(zip(keys, paths, strict=True))
        if paged:
            options = {key: value for key, value in resolved.items() if key != "cursor"}
            query = (scope, member, json.dumps(options, sort_keys=True))
            fn = {"read_file": read_page, "search_files": search_page}[member]
            return fn(root, resolved, query)
        return operation(root, resolved)
    except CoreError:
        raise
    except (KeyError, LookupError, ValueError, regex.error) as exc:
        raise CoreError("INVALID_ARGUMENT", "文件参数、编码或搜索表达式无效") from exc
    except TimeoutError as exc:
        raise CoreError("TOOL_TIMEOUT", "文件匹配超时") from exc
    except OSError as exc:
        if paged and "cursor" in arguments and exc.errno == errno.ENOENT:
            raise CoreError("WORKSPACE_CURSOR_STALE", "续查路径已改变") from exc
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise CoreError("ACCESS_DENIED", "文件路径包含链接或非目录") from exc
        raise CoreError("TOOL_FAILED", "文件不可访问或操作失败") from exc
