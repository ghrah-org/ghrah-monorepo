# SPDX-License-Identifier: Apache-2.0
"""原生空图的启动许可、进程映像及控制连接核验。"""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

from ghrah_kernel.process_reconciliation import EXIT_ACK
from ghrah_kernel.snapshot_contract import SNAPSHOT_PAGES

from .kernel_entry import NativeKernelEntry
from .manifest import Distribution
from .package_runtime import NATIVE_PIN, NATIVE_SHA256


class NativePlanError(ValueError):
    """计划声明了原生内核，但未通过代内核验。"""


def identity() -> dict:
    """仅输出已签收的制品身份，不包含凭证或会话句柄。"""
    return {
        "backend": "rust",
        "package": NATIVE_PIN["id"],
        "version": NATIVE_PIN["version"],
        "revision": NATIVE_PIN["revision"],
        "sha256": NATIVE_SHA256,
    }


def check_empty_graph(distribution: Distribution) -> None:
    """只允许正式空图进入原生启动，其他服务图仍可独立预检。"""
    host = distribution.host
    if (
        distribution.services
        or distribution.names is not None
        or distribution.initial
        or distribution.project_agents is not None
        or host["launches"] != []
        or set(host["callers"]) != {"control"}
        or host["callers"]["control"]["resolution_scope"] is not None
    ):
        raise ValueError("原生内核当前只允许无命名根的空服务图")


def check_program(entry: NativeKernelEntry) -> None:
    """在创建进程前再次核对文件，拒绝预检后被替换的程序。"""
    path = entry.path
    if (
        sys.platform != "linux"
        or entry.distribution_id != "kernel-only"
        or entry.version != NATIVE_PIN["version"]
        or entry.sha256 != NATIVE_SHA256
        or not path.is_absolute()
        or path.parts[-4:] != ("packages", entry.package, "bin", entry.package)
        or path.resolve(strict=True) != path
    ):
        raise ValueError("原生内核需要 kernel-only 的已验收绝对路径和制品身份")
    info = path.stat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o755
        or not os.access(path, os.X_OK)
    ):
        raise ValueError("原生内核程序类型或执行权限不符")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != entry.sha256:
            raise ValueError("原生内核程序摘要不符")


def check_session(entry: NativeKernelEntry, pid: int, session: dict, principal: str) -> None:
    """核对实际进程与引导权限，缺能力时禁止降级到旧监督协议。"""
    image = Path(f"/proc/{pid}/exe")
    if image.resolve(strict=True) != entry.path or not image.samefile(entry.path):
        raise RuntimeError("原生内核进程与锁定入口不符")
    with image.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != entry.sha256:
            raise RuntimeError("原生内核运行映像摘要不符")
    if (
        session["principal"] != principal
        or session["domain_id"] is not None
        or session["resolution_scope"] is not None
        or not all(
            isinstance(session.get(key), str) and session[key]
            for key in ("session_id", "proc_handle", "supervision_events")
        )
        or session.get(SNAPSHOT_PAGES) is not True
        or session.get(EXIT_ACK) is not True
    ):
        raise RuntimeError("原生内核控制身份、快照分页或退出确认能力不符")


def handshake_receipt(session: dict, snapshot: dict) -> dict:
    """只记录已验证的权限和空图事实，不输出管理句柄。"""
    if snapshot["policy_requests"] != []:
        raise RuntimeError("原生空图存在待裁定请求")
    return {
        "management": bool(session["proc_handle"]),
        "namespace_root": session["ns_root_handle"] is not None,
        "snapshot_pages": session[SNAPSHOT_PAGES],
        "exit_ack": session[EXIT_ACK],
        "snapshot_revision": snapshot["revision"],
        "domain_count": len(snapshot["domains"]),
    }


def check_report(root: Path, pid: int, version: str, receipt: dict) -> None:
    """交叉核对在线关机回执与进程退出前落盘的最终记录。"""
    report = json.loads((root / "kernel.json").read_bytes())
    stats = report["stats"]
    if (
        report["shutdown"] != receipt
        or receipt["version"] != version
        or receipt["domain_count"] != 0
        or stats["kernel_pid"] != pid
        or stats["version"] != version
        or stats["domains_live"] != 0
        or report["domains"] != []
        or report["unhandled_policy"] != []
        or report["errors"] != []
    ):
        raise RuntimeError("原生内核最终记录与空图关机回执不符")
