"""能力目录树的确定性归档编码与受限解码。"""

from __future__ import annotations

import gzip
import io
import tarfile
import unicodedata

from ghrah.ability_authority.models import (
    MAX_ARCHIVE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TREE_BYTES,
    validate_relative_path,
)
from ghrah.legacy.errors import CoreError

_MAX_TAR_BYTES = MAX_TREE_BYTES + MAX_FILES * 4096 + 2 * 1024 * 1024


def encode_tree(files: dict[str, bytes]) -> bytes:
    """把普通文件映射编码为确定的 gzip tar 归档。"""
    if len(files) > MAX_FILES:
        raise CoreError("ARCHIVE_TOO_LARGE", "文件数量超过上限")
    total = 0
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name in sorted(files, key=lambda item: item.encode("utf-8")):
            validate_relative_path(name)
            data = files[name]
            if not isinstance(data, bytes):
                raise CoreError("INVALID_ARCHIVE", "归档内容必须为字节")
            total += len(data)
            if len(data) > MAX_FILE_BYTES or total > MAX_TREE_BYTES:
                raise CoreError("ARCHIVE_TOO_LARGE", "目录树超过大小上限")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info, io.BytesIO(data))
    output = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed:
        compressed.write(tar_buffer.getvalue())
    return output.getvalue()


def _decompress(raw: bytes) -> bytes:
    """检查 gzip 头与大小后解压归档。"""
    if not isinstance(raw, bytes) or len(raw) < 18 or len(raw) > MAX_ARCHIVE_BYTES:
        raise CoreError("INVALID_ARCHIVE", "归档为空、截断或超过大小上限")
    if raw[:3] != b"\x1f\x8b\x08" or int.from_bytes(raw[4:8], "little") != 0:
        raise CoreError("INVALID_ARCHIVE", "归档必须是 mtime 为零的 gzip 流")
    if raw[3] & 0x1E:
        raise CoreError("INVALID_ARCHIVE", "归档包含非确定性 gzip 头字段")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as stream:
            payload = stream.read(_MAX_TAR_BYTES + 1)
    except (OSError, EOFError, ValueError) as exc:
        raise CoreError("INVALID_ARCHIVE", "归档无法解压") from exc
    if len(payload) > _MAX_TAR_BYTES:
        raise CoreError("ARCHIVE_TOO_LARGE", "归档解压后超过大小上限")
    if not payload:
        raise CoreError("INVALID_ARCHIVE", "归档不包含目录树")
    return payload


def _member_bytes(archive: tarfile.TarFile, member: tarfile.TarInfo, remaining: int) -> bytes:
    """读取一个普通成员并校验声明大小。"""
    if member.size > MAX_FILE_BYTES or member.size > remaining:
        raise CoreError("ARCHIVE_TOO_LARGE", "目录树超过大小上限")
    handle = archive.extractfile(member)
    if handle is None:
        raise CoreError("INVALID_ARCHIVE", "归档成员不可读取")
    data = handle.read(member.size + 1)
    if len(data) != member.size:
        raise CoreError("INVALID_ARCHIVE", "归档成员长度与声明不符")
    return data


def decode_tree(raw: bytes) -> dict[str, bytes]:
    """解码确定性目录树归档并拒绝链接、越界路径和非常规成员。"""
    payload = _decompress(raw)
    files: dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) > MAX_FILES:
                raise CoreError("ARCHIVE_TOO_LARGE", "文件数量超过上限")
            for member in members:
                if not member.isfile() or member.islnk() or member.issym() or member.sparse:
                    raise CoreError("INVALID_ARCHIVE", "归档只允许普通文件")
                if (
                    member.mtime != 0
                    or member.uid != 0
                    or member.gid != 0
                    or member.uname != ""
                    or member.gname != ""
                    or member.mode != 0o644
                ):
                    raise CoreError("INVALID_ARCHIVE", "归档元数据不是确定性规范值")
                name = validate_relative_path(member.name)
                if unicodedata.normalize("NFC", name) != name:
                    raise CoreError("UNSAFE_PATH", "归档路径必须为 NFC 规范形式")
                if name in files:
                    raise CoreError("INVALID_ARCHIVE", "归档包含重复路径")
                data = _member_bytes(archive, member, MAX_TREE_BYTES - total)
                total += len(data)
                files[name] = data
    except CoreError:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        raise CoreError("INVALID_ARCHIVE", "归档不是有效的确定性格式 tar") from exc
    if not files:
        raise CoreError("INVALID_ARCHIVE", "归档不包含普通文件")
    return files
