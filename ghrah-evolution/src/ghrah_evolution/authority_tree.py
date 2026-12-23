"""能力目录树归档与摘要的确定性编解码，供 Core 绑定复用。"""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile

MAX_FILES = 256
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TREE_BYTES = 32 * 1024 * 1024


def valid_binding_path(path: object) -> bool:
    """校验 Kernel 资源路径不含空白或控制字符，避免绑定到错误资源。"""
    return (
        isinstance(path, str)
        and 1 <= len(path) <= 512
        and path.startswith("/")
        and all(char.isprintable() and not char.isspace() for char in path)
    )


def sha256_digest(data: bytes) -> str:
    """计算带算法前缀的小写摘要。"""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def encode_tree(files: dict[str, bytes]) -> bytes:
    """按 Core 归档协议编码确定性 gzip tar，供上传分块。"""
    if not files or len(files) > MAX_FILES:
        raise ValueError("候选目录树文件数量超出上限")
    total = sum(len(data) for data in files.values())
    if total > MAX_TREE_BYTES or any(len(data) > MAX_FILE_BYTES for data in files.values()):
        raise ValueError("候选目录树超出大小上限")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name in sorted(files, key=lambda item: item.encode("utf-8")):
            data = files[name]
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
        compressed.write(buffer.getvalue())
    return output.getvalue()
