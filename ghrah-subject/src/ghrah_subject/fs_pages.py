"""只读工具的可重试分页位置与增量文本解码。"""

import codecs
import json
import os
import re
from collections import OrderedDict
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import Any, TextIO
from uuid import uuid4

from ghrah.legacy.ability.records import encode_tool_json
from ghrah.legacy.errors import CoreError

CHUNK = 4096
SCAN_BYTES = 8 << 20
BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
type Position = tuple[int, int]
type Stamp = tuple[int, int, int, int, int]


def stamp(info: os.stat_result) -> Stamp:
    """标识当前打开的文件或目录版本。"""
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def require_version(saved: Stamp | None, actual: Stamp) -> None:
    """拒绝在已变化的源上套用旧位置。"""
    if saved is not None and saved != actual:
        raise CoreError("WORKSPACE_CURSOR_STALE", "分页源已改变，请重新查询")


class Pages:
    """缓存有限数量的不含文件句柄的检查点，重复领取同一位置互不影响。"""

    def __init__(self) -> None:
        self._items = OrderedDict()
        self._lock = Lock()

    def load(self, token: str, query: tuple) -> Any:
        """校验请求归属并返回独立的续读状态。"""
        with self._lock:
            entry = self._items.get(token)
            if entry is None or entry[0] != query:
                raise CoreError("WORKSPACE_CURSOR_STALE", "续读位置已失效或不属于当前查询")
            self._items.move_to_end(token)
            return deepcopy(entry[1])

    def result(self, result: dict, query: tuple, state: object | None, reason: str | None) -> dict:
        """检验完整 JSON 后再发布游标。"""
        token = uuid4().hex if state is not None else None
        result.update(next_cursor=token, stop_reason=reason, truncated=reason is not None)
        encode_tool_json(result)
        if token is not None:
            with self._lock:
                self._items[token] = (query, state)
                if len(self._items) > 256:
                    self._items.popitem(last=False)
        return result


PAGES = Pages()


def json_bytes(value: object) -> int:
    """计算工具线上格式占用的 UTF-8 字节数。"""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def page_overhead(result: dict) -> int:
    """预留完整回执及最长停止原因、游标所需的 JSON 字节。"""
    return json_bytes(
        {
            **result,
            "next_cursor": "0" * 32,
            "truncated": False,
            "stop_reason": "directory_entry_limit",
        }
    )


def _mark_invalid(error: UnicodeDecodeError) -> tuple[str, int]:
    # 预读块可能包含下一页的无效数据，只在消费对应文本时报告编码错误。
    return "\udcff", error.end


codecs.register_error("ghrah_workspace_read", _mark_invalid)


@dataclass(frozen=True, slots=True)
class Fragment:
    text: str
    ending: str
    after: Position


def fragments(reader: TextIO, position: Position) -> Iterator[Fragment]:
    """按块切分与 splitlines 相同的行界，位置包含解码器 cookie 和块内字符偏移。"""
    cookie, skip = position
    reader.seek(cookie)
    while block := reader.read(CHUNK):
        if block.endswith("\r"):
            end = reader.tell()
            if reader.read(1) == "\n":
                block += "\n"
            else:
                reader.seek(end)
        next_cookie = reader.tell()
        start = skip
        for match in BREAK.finditer(block, start):
            stop = match.end()
            after = (next_cookie, 0) if stop == len(block) else (cookie, stop)
            yield Fragment(block[start : match.start()], match[0], after)
            start = stop
        if start < len(block):
            yield Fragment(block[start:], "", (next_cookie, 0))
        cookie, skip = next_cookie, 0
