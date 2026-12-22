"""Core 私有的分支正文文件。外部只看到内容摘要，不能提交宿主路径。"""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path

from ghrah.legacy.ability.records import MAX_TOOL_BYTES, JsonValue, encode_payload_json
from ghrah.legacy.errors import CoreError


def saved_limit(db: sqlite3.Connection, turn: str, step: int) -> int | None:
    """等待期间沿用发起工具的那一次模型预检，不读取分支最新设置。"""
    row = db.execute(
        "SELECT json_extract(policy,'$.payload_fold_bytes') FROM turn_tool_snapshots "
        "WHERE turn_id=? AND iteration=?",
        (turn, step - 1),
    ).fetchone()
    return row[0] if row else None


class PayloadFiles:
    """每个 Agent 的每个分支独立寻址，同一正文在同一范围内只保留一份。"""

    def __init__(self, db: sqlite3.Connection, agent: str, branch: str) -> None:
        self._db = db
        self._scope = hashlib.sha256(json.dumps([agent, branch]).encode()).hexdigest()

    def _path(self, name: str, *, create: bool = False) -> Path:
        if not isinstance(name, str) or not re.fullmatch(r"[a-f0-9]{64}\.json", name):
            raise CoreError("INVALID_ARGUMENT", "正文文件引用无效")
        database = self._db.execute("PRAGMA database_list").fetchone()[2]
        if not database:
            raise CoreError("PAYLOAD_UNAVAILABLE", "正文文件需要持久数据根")
        root = Path(database + ".payloads")
        folder = root / self._scope
        for path in (root, folder):
            if path.is_symlink():
                raise CoreError("PAYLOAD_UNAVAILABLE", "正文文件目录异常")
            if create:
                path.mkdir(mode=0o700, exist_ok=True)
        return folder / name

    def _read(self, name: str) -> bytes:
        path = self._path(name)
        if path.is_symlink() or not path.is_file():
            raise CoreError("PAYLOAD_UNAVAILABLE", "当前分支没有可用的正文文件")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() + ".json" != name:
            raise CoreError("PAYLOAD_UNAVAILABLE", "正文文件完整性检查失败")
        return raw

    def reference(self, raw: bytes, *, persist: bool = True) -> dict:
        """先原子发布完整 JSON，再在数据库内提交引用。重送比对不产生新文件。"""
        name = hashlib.sha256(raw).hexdigest() + ".json"
        if persist:
            try:
                path = self._path(name, create=True)
                if path.exists():
                    self._read(name)
                else:
                    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
                    try:
                        with stream:
                            stream.write(raw)
                            stream.flush()
                            os.fsync(stream.fileno())
                        os.replace(stream.name, path)
                    finally:
                        Path(stream.name).unlink(missing_ok=True)
            except OSError as exc:
                raise CoreError("PAYLOAD_UNAVAILABLE", "无法保存完整正文") from exc
        return {"file_ref": name, "bytes": len(raw)}

    def project(self, value: JsonValue, limit: int, *, result: bool = False) -> JsonValue:
        """只折叠模型可见的副本。按 JSON 转义后的实际长度给首尾分配空间。"""
        raw = encode_payload_json(value).encode()
        if len(raw) <= limit:
            return value
        ref = self.reference(raw)
        if result and isinstance(value, dict):
            for key in ("effect", "error", "next_cursor"):
                field = value.get(key)
                if isinstance(field, str) and len(field) <= 128:
                    ref[key] = field

        def preview(n: int) -> dict:
            return {
                "head": raw[:n].decode(errors="ignore"),
                **ref,
                "tail": raw[len(raw) - n :].decode(errors="ignore"),
            }

        # 极小额度仍保留引用和首尾各一个完整字符，避免首尾重叠。
        minimum = min(4, len(raw) // 2)
        lower, upper = minimum, max(minimum, limit // 2)
        while lower < upper:
            mid = (lower + upper + 1) // 2
            if len(encode_payload_json(preview(mid)).encode()) <= limit:
                lower = mid
            else:
                upper = mid - 1
        return preview(lower)

    def page(self, name: str, offset: int, limit: int, *, budget: int | None = None) -> dict:
        """校验版本后以 Unicode 字符分页，避免一页内容再次触发折叠。"""
        if type(offset) is not int or offset < 0 or type(limit) is not int or limit < 1:
            raise CoreError("INVALID_ARGUMENT", "正文分页参数无效")
        try:
            text = self._read(name).decode()
        except (OSError, UnicodeError) as exc:
            raise CoreError("PAYLOAD_UNAVAILABLE", "正文文件不可读") from exc
        if offset >= len(text):
            raise CoreError("INVALID_ARGUMENT", "正文偏移越界")
        size = min(limit, len(text) - offset, budget or MAX_TOOL_BYTES)
        while size:
            end = offset + size
            page = {"text": text[offset:end], "next_offset": end if end < len(text) else None}
            if len(encode_payload_json(page).encode()) <= (budget or MAX_TOOL_BYTES):
                return page
            size //= 2
        raise CoreError("PAYLOAD_BUDGET_TOO_SMALL", "折叠额度无法容纳单个字符及分页字段")
