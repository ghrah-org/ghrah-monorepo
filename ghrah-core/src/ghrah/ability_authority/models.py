"""Core 权威能力存储共享的常量、校验与结果归一。"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime
from typing import Any

from ghrah.legacy.errors import CoreError

DIGEST_ALGORITHM = "ghrah-tree-v1"
ARCHIVE_FORMAT = "ghrah-tree+gzip/v1"
MAX_TREE_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES = 256
MAX_CHUNK_BYTES = 64 * 1024
MAX_SNAPSHOT_PAGE_BYTES = 1024 * 1024
_UPLOAD_TTL_SECONDS = 3600

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_PATH_MAX = 512


def now_iso() -> str:
    """返回秒精度的 UTC 时间戳。"""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    """生成不可预测且带领域前缀的标识符。"""
    return f"{prefix}_{secrets.token_hex(12)}"


def require_text(value: object, field: str, *, maximum: int = 256) -> str:
    """校验必填字符串的长度和类型。"""
    if not isinstance(value, str) or not value or len(value) > maximum or "\x00" in value:
        raise CoreError("INVALID_ARGUMENT", f"{field} 必须是非空字符串")
    return value


def optional_text(value: object, field: str, *, maximum: int = 2000) -> str | None:
    """校验可为空的可选文本字段。"""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise CoreError("INVALID_ARGUMENT", f"{field} 必须是字符串")
    return value


def require_int(value: object, field: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    """校验整数范围并拒绝布尔值冒充整数。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise CoreError("INVALID_ARGUMENT", f"{field} 必须是整数")
    if value < minimum or (maximum is not None and value > maximum):
        raise CoreError("INVALID_ARGUMENT", f"{field} 超出允许范围")
    return value


def digest_or_error(value: object, field: str = "digest") -> str:
    """校验带算法前缀的小写 SHA-256 摘要。"""
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise CoreError("INVALID_ARGUMENT", f"{field} 必须是 sha256:<64hex>")
    return value


def hex_or_prefixed_digest(value: object, field: str) -> str:
    """接受 64 位小写十六进制或带 sha256 前缀的摘要并归一。"""
    if isinstance(value, str) and _HEX64.fullmatch(value):
        return f"sha256:{value}"
    return digest_or_error(value, field)


def canonical_json(value: object) -> str:
    """以稳定排序和紧凑分隔符序列化可比较载荷。"""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def payload_hash(value: object) -> str:
    """计算幂等请求载荷的 SHA-256 摘要。"""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def strict_mapping(value: object, field: str, keys: tuple[str, ...]) -> dict[str, Any]:
    """校验映射字段的键集合与字符串键。"""
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise CoreError("INVALID_ARGUMENT", f"{field} 必须是对象")
    if set(value) != set(keys):
        raise CoreError("INVALID_ARGUMENT", f"{field} 缺少必需字段或包含未知字段")
    return value


def validate_relative_path(value: object) -> str:
    """校验快照内的普通相对 POSIX 路径。"""
    if not isinstance(value, str) or not value or len(value) > _PATH_MAX:
        raise CoreError("UNSAFE_PATH", "快照路径无效")
    if value.startswith("/") or "\\" in value or "\x00" in value:
        raise CoreError("UNSAFE_PATH", "快照路径必须是相对 POSIX 路径")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise CoreError("UNSAFE_PATH", "快照路径不得包含空段、点段或父目录")
    return value
