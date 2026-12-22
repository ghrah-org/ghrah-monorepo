"""按行偏移从授权文件读取可直接交付的文本页。"""

import os
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from time import monotonic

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


@dataclass(slots=True)
class ReadPosition:
    version: Stamp
    position: Position = (0, 0)
    line: int = 0
    at_start: bool = True


def read_page(root: Path, args: dict, query: tuple) -> dict:
    """按源大小无关的扫描和回执预算读取，续页可从行内恢复。"""
    path = fs_paths.parts(root, args["file_path"], file=True)
    offset, limit = args.get("offset", 0), args.get("limit", 0)
    numbered = bool(offset or limit)
    result = {"file_path": str(root.joinpath(*path)), "total_lines": None, "content": ""}
    if numbered:
        result.update(offset=offset, limit=limit)
    with fs_paths.directory(root, path[:-1]) as fd, fs_paths.open_regular(fd, path[-1]) as source:
        version = stamp(os.fstat(source.fileno()))
        state = PAGES.load(args["cursor"], query) if "cursor" in args else ReadPosition(version)
        require_version(state.version, version)
        result["starts_mid_line"] = state.line >= offset and not state.at_start
        pieces = []
        # 最后一页的总行数也需要容纳在回执里。
        space = MAX_TOOL_BYTES - page_overhead({**result, "total_lines": max(version[2], 1000)})
        scanned = completed = 0
        deadline = monotonic() + 2
        reason = None
        with TextIOWrapper(
            source,
            encoding=args.get("encoding", "utf-8"),
            errors="ghrah_workspace_read",
            newline="",
        ) as reader:
            for part in fragments(reader, state.position):
                if limit and completed == limit:
                    reason = "line_limit"
                    break
                if scanned >= SCAN_BYTES or (scanned and monotonic() >= deadline):
                    reason = "scan_budget" if scanned >= SCAN_BYTES else "time_budget"
                    break
                if "\udcff" in part.text:
                    raise CoreError("INVALID_ARGUMENT", "文件包含无效编码")
                if state.line >= offset:
                    prefix = ""
                    if numbered and state.at_start:
                        prefix = ("\n" if pieces else "") + f"{state.line + 1}: "
                    piece = prefix + part.text + ("" if numbered else part.ending)
                    size = json_bytes(piece) - 2
                    if size > space:
                        if not pieces:
                            raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "路径和文本片段无法装入回执")
                        reason = "output_budget"
                        break
                    pieces.append(piece)
                    space -= size
                    completed += bool(part.ending)
                scanned += len(part.text.encode()) + len(part.ending.encode())
                state.position = part.after
                state.at_start = bool(part.ending)
                state.line += state.at_start
            require_version(version, stamp(os.fstat(source.fileno())))
            if reason is None:
                result["total_lines"] = state.line + int(not state.at_start)
            result["content"] = "".join(pieces)
            return PAGES.result(result, query, state if reason else None, reason)
