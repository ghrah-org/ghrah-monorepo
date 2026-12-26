# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
# SPDX-License-Identifier: Apache-2.0

"""只接受由独立批次锁定的 Linux 宿主和原始回执。"""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from _kernel_process import digest

VECTORS = "6f992dba30f675156593fa39f447e7687fc301e79ba42910fb8e01f18f0c81a7"
HOST = "x86_64-unknown-linux-gnu"
PROGRAM = "ghrah-kernel-rs"


def _unique(items: list[tuple]) -> dict:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("回执含重复字段")
    return result


def _validate(data: dict) -> None:
    if (
        type(data["schema"]) is not int
        or data["schema"] != 1
        or data["package"] != PROGRAM
        or data["version"] != "0.1.0"
        or data["target"] != HOST
        or f"host: {HOST}" not in data["rustc"].splitlines()
        or data["profile"] != "release"
        or data["features"] != []
        or data["vectors_sha256"] != VECTORS
        or data["license"] != "Apache-2.0"
    ):
        raise ValueError("内核版本、平台、向量或构建规格不兼容")
    source = data["source"]
    files = source["files"]
    if (
        not re.fullmatch("[0-9a-f]{40}", source["commit"])
        or not {"Cargo.lock", "Cargo.toml", "rust-toolchain.toml", "src/main.rs"} <= files.keys()
        or not all(re.fullmatch("[0-9a-f]{64}", v) for v in files.values())
        or hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        != source["manifest_sha256"]
        or not re.fullmatch("[0-9a-f]{64}", data["licenses_sha256"])
        or not isinstance(data["tests"], list)
        or not data["tests"]
    ):
        raise ValueError("内核来源或测试记录不完整")


def verify(binary: Path, receipt: Path, trusted: str) -> dict:
    """先核验独立提供的摘要，再检查回执与实际文件的对应关系。"""
    if receipt.is_symlink() or not receipt.is_file():
        raise ValueError("需要普通回执文件")
    raw = receipt.read_bytes()
    if hashlib.sha256(raw).hexdigest() != trusted:
        raise ValueError("受信回执摘要不符")
    data = json.loads(raw, object_pairs_hook=_unique)
    info = binary.lstat()
    try:
        _validate(data)
        if (
            not stat.S_ISREG(info.st_mode)
            or not os.access(binary, os.X_OK)
            or info.st_mode & 0o7022
            or binary.name != PROGRAM
            or data["binary"]
            != {
                "path": PROGRAM,
                "mode": stat.S_IMODE(info.st_mode),
                "size": info.st_size,
                "sha256": digest(binary),
            }
        ):
            raise ValueError("受测程序的路径、权限、大小或摘要不符")
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("制品回执格式无效") from exc
    return data
