"""在当前授权目录内逐页搜索，保留已经得到的匹配和扫描位置。"""

import fnmatch
import os
import stat
from collections import deque
from dataclasses import dataclass, field
from io import TextIOWrapper
from itertools import islice
from pathlib import Path
from time import monotonic
from typing import TextIO

import regex
from ghrah.legacy.ability.records import MAX_TOOL_BYTES
from ghrah.legacy.errors import CoreError

from . import fs_paths
from .fs_pages import (
    PAGES,
    SCAN_BYTES,
    Position,
    Stamp,
    fragments,
    json_bytes,
    page_overhead,
    require_version,
    stamp,
)

MAX_LINE_CHARS = 8 << 20
MAX_ENTRIES = 10_000
SNIPPET = 2048


class _PageStopError(Exception):
    def __init__(self, reason: str, *, terminal: bool = False) -> None:
        self.reason, self.terminal = reason, terminal


@dataclass(slots=True)
class Directory:
    path: tuple[str, ...]
    version: Stamp
    index: int = 0


@dataclass(slots=True)
class File:
    path: tuple[str, ...]
    version: Stamp
    binary_offset: int = 0
    checked: bool = False
    position: Position = (0, 0)
    number: int = 0
    before: deque[str] = field(default_factory=deque)
    pending: deque[tuple[int, str, bool]] = field(default_factory=deque)


@dataclass(slots=True)
class Search:
    directories: list[Directory] = field(default_factory=list)
    file: File | None = None
    emitted: int = 0
    terminal_reason: str | None = None


class _Page:
    def __init__(self, root: Path, args: dict, state: Search) -> None:
        self.root, self.args, self.state = root, args, state
        self.result = {
            "matches": [],
            "total": None,
            "pattern": args["pattern"],
            "path": args["path"],
        }
        self.space = MAX_TOOL_BYTES - page_overhead({**self.result, "total": state.emitted + 1000})
        self.expression = regex.compile(
            args["pattern"], regex.IGNORECASE if args.get("ignore_case") else 0
        )
        self.context = args.get("context_lines", 0)
        self.deadline = monotonic() + 2
        self.scanned = self.entries = 0
        self.listings = {}

    def check_budget(self) -> None:
        if self.scanned >= SCAN_BYTES or self.entries >= MAX_ENTRIES:
            raise _PageStopError("scan_budget")
        if (self.scanned or self.entries) and monotonic() >= self.deadline:
            raise _PageStopError("time_budget")

    def next_file(self) -> None:
        while self.state.directories:
            self.check_budget()
            directory = self.state.directories[-1]
            if directory.path not in self.listings:
                with fs_paths.directory(self.root, directory.path) as fd:
                    require_version(directory.version, stamp(os.fstat(fd)))
                    with os.scandir(fd) as items:
                        names = sorted(item.name for item in islice(items, MAX_ENTRIES + 1))
                    if len(names) > MAX_ENTRIES:
                        raise _PageStopError("directory_entry_limit", terminal=True)
                    self.listings[directory.path] = names
            names = self.listings[directory.path]
            if directory.index == len(names):
                del self.listings[directory.path]
                self.state.directories.pop()
                continue
            name = names[directory.index]
            directory.index += 1
            self.entries += 1
            with fs_paths.directory(self.root, directory.path) as fd:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            path = (*directory.path, name)
            if stat.S_ISDIR(info.st_mode):
                self.state.directories.append(Directory(path, stamp(info)))
            elif stat.S_ISREG(info.st_mode) and self.included(name):
                self.state.file = File(path, stamp(info))
                return

    def included(self, name: str) -> bool:
        return not self.args.get("include") or fnmatch.fnmatchcase(name, self.args["include"])

    def drain(self, file: File, *, eof: bool = False) -> None:
        while file.pending and (eof or len(file.pending) > self.context):
            number, snippet, matched = file.pending[0]
            if matched:
                after = [text for _, text, _ in islice(file.pending, 1, self.context + 1)]
                text = "\n".join((*file.before, snippet, *after))[:SNIPPET]
                match = {"file": str(self.root.joinpath(*file.path)), "line": number, "text": text}
                size = json_bytes(match) + 1
                if size > self.space:
                    if not self.result["matches"]:
                        raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "搜索匹配无法装入工具回执")
                    raise _PageStopError("output_budget")
                self.result["matches"].append(match)
                self.space -= size
                self.state.emitted += 1
            file.pending.popleft()
            file.before.append(snippet)
            if len(file.before) > self.context:
                file.before.popleft()
            if len(self.result["matches"]) == self.args.get("max_results", 50):
                raise _PageStopError("result_limit")

    def scan(self, file: File) -> None:
        with (
            fs_paths.directory(self.root, file.path[:-1]) as fd,
            fs_paths.open_regular(fd, file.path[-1]) as source,
        ):
            require_version(file.version, stamp(os.fstat(source.fileno())))
            try:
                # 先检查 NUL，避免把前段像文本的二进制文件作为匹配交付。允许跨页接续这次检查。
                if not file.checked:
                    source.seek(file.binary_offset)
                    while file.binary_offset < file.version[2]:
                        self.check_budget()
                        data = source.read(min(64 * 1024, SCAN_BYTES - self.scanned))
                        if not data:
                            break
                        self.scanned += len(data)
                        file.binary_offset += len(data)
                        if b"\0" in data:
                            return
                    file.checked = True
                reader = TextIOWrapper(source, encoding="utf-8", errors="replace", newline="")
                try:
                    if self.state.terminal_reason is None:
                        try:
                            self.scan_lines(file, reader)
                        except _PageStopError as stop:
                            if not stop.terminal:
                                raise
                            self.state.terminal_reason = stop.reason
                    if self.state.terminal_reason:
                        self.drain(file, eof=True)
                        raise _PageStopError(self.state.terminal_reason, terminal=True)
                finally:
                    reader.detach()
            finally:
                require_version(file.version, stamp(os.fstat(source.fileno())))

    def scan_lines(self, file: File, reader: TextIO) -> None:
        self.drain(file)
        self.check_budget()
        parts = []
        length = 0
        after = file.position
        for fragment in fragments(reader, file.position):
            parts.append(fragment.text)
            length += len(fragment.text)
            if length > MAX_LINE_CHARS:
                raise _PageStopError("regex_line_limit", terminal=True)
            after = fragment.after
            if fragment.ending:
                line = "".join(parts)
                self.match_line(file, line, after)
                parts.clear()
                self.scanned += len(line.encode()) + len(fragment.ending.encode())
                length = 0
                self.check_budget()
        if parts:
            line = "".join(parts)
            self.match_line(file, line, after)
            self.scanned += len(line.encode())
        self.drain(file, eof=True)

    def match_line(self, file: File, line: str, after: Position) -> None:
        try:
            matched = self.expression.search(line, timeout=0.05) is not None
        except TimeoutError:
            raise _PageStopError("regex_timeout", terminal=True) from None
        file.position = after
        file.number += 1
        file.pending.append((file.number, line[:SNIPPET], matched))
        self.drain(file)


def search_page(root: Path, args: dict, query: tuple) -> dict:
    """按稳定遍历顺序扫描，完整结束时报告总匹配数。"""
    path = fs_paths.parts(root, args["path"])
    resume = "cursor" in args
    state = PAGES.load(args["cursor"], query) if resume else Search()
    page = _Page(root, args, state)
    try:
        if resume:
            for directory in state.directories:
                with fs_paths.directory(root, directory.path) as fd:
                    require_version(directory.version, stamp(os.fstat(fd)))
        else:
            with fs_paths.directory(root, path[:-1]) as fd:
                info = os.stat(path[-1], dir_fd=fd, follow_symlinks=False) if path else os.fstat(fd)
            if stat.S_ISDIR(info.st_mode):
                state.directories.append(Directory(path, stamp(info)))
            elif not stat.S_ISREG(info.st_mode):
                raise CoreError("ACCESS_DENIED", "搜索只接受普通文件或目录")
            elif page.included(path[-1]):
                state.file = File(path, stamp(info))
        while state.file or state.directories:
            if state.file is None:
                page.next_file()
            if state.file:
                page.scan(state.file)
                state.file = None
    except _PageStopError as stop:
        return PAGES.result(page.result, query, None if stop.terminal else state, stop.reason)
    page.result["total"] = state.emitted
    return PAGES.result(page.result, query, None, None)
