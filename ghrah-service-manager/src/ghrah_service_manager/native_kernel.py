# SPDX-License-Identifier: Apache-2.0
"""原生内核的启动许可、进程映像及控制连接核验。"""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

from ghrah_kernel.process_reconciliation import EXIT_ACK
from ghrah_kernel.snapshot_contract import SNAPSHOT_PAGES

from .kernel_entry import NativeKernelEntry
from .manifest import SCOPE, Distribution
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


SERVICE_PROFILES = frozenset(
    {"core-minimal", "agent-room", "subject-project", "subject-abilities", "ghrah"}
)


def check_graph(distribution: Distribution) -> None:
    """仅接纳已核验的空图，或由同一命名根和系统解析范围引导的服务图。"""
    entry = distribution.kernel
    host = distribution.host
    if not isinstance(entry, NativeKernelEntry) or set(host["callers"]) != {"control"}:
        raise ValueError("原生内核需要唯一的管理入口")
    scope = host["callers"]["control"]["resolution_scope"]
    if entry.distribution_id == "kernel-only":
        if (
            distribution.services
            or distribution.names is not None
            or distribution.initial
            or distribution.project_agents is not None
            or host["launches"] != []
            or scope is not None
        ):
            raise ValueError("kernel-only 仅允许无命名根的空服务图")
        return
    if (
        entry.distribution_id not in SERVICE_PROFILES
        or scope != SCOPE
        or distribution.names not in distribution.services
        or distribution.initial[:1] != (distribution.names,)
        or sorted(row["key"] for row in host["launches"]) != sorted(distribution.services)
    ):
        raise ValueError("原生服务图的发行版、命名根、解析范围或启动目录不符")


def check_program(entry: NativeKernelEntry) -> None:
    """在创建进程前再次核对文件，拒绝预检后被替换的程序。"""
    path = entry.path
    if (
        sys.platform != "linux"
        or entry.distribution_id not in SERVICE_PROFILES | {"kernel-only"}
        or entry.version != NATIVE_PIN["version"]
        or entry.sha256 != NATIVE_SHA256
        or not path.is_absolute()
        or path.parts[-4:] != ("packages", entry.package, "bin", entry.package)
        or path.resolve(strict=True) != path
    ):
        raise ValueError("原生内核需要已验收绝对路径和制品身份")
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
        or session["resolution_scope"]
        != (None if entry.distribution_id == "kernel-only" else SCOPE)
        or not all(
            isinstance(session.get(key), str) and session[key]
            for key in ("session_id", "proc_handle", "supervision_events")
        )
        or session.get(SNAPSHOT_PAGES) is not True
        or session.get(EXIT_ACK) is not True
    ):
        raise RuntimeError("原生内核控制身份、快照分页或退出确认能力不符")


def handshake_receipt(session: dict, snapshot: dict) -> dict:
    """只记录已验证的权限和服务启动前的快照事实，不输出管理句柄。"""
    if snapshot["policy_requests"] != []:
        raise RuntimeError("原生内核启动前存在待裁定请求")
    return {
        "management": bool(session["proc_handle"]),
        "namespace_root": session["ns_root_handle"] is not None,
        "snapshot_pages": session[SNAPSHOT_PAGES],
        "exit_ack": session[EXIT_ACK],
        "snapshot_revision": snapshot["revision"],
        "domain_count": len(snapshot["domains"]),
    }


def check_report(root: Path, pid: int, version: str, receipt: dict, *, empty: bool) -> None:
    """交叉核对在线关机回执与进程退出前落盘的最终记录。"""
    report = json.loads((root / "kernel.json").read_bytes())
    stats = report["stats"]
    domains = report["domains"]
    if (
        report["shutdown"] != receipt
        or receipt["version"] != version
        or type(receipt["domain_count"]) is not int
        or not isinstance(domains, list)
        or receipt["domain_count"] != len(domains)
        or len({d["domain_id"] for d in domains}) != len(domains)
        or (empty and receipt["domain_count"] != 0)
        or stats["kernel_pid"] != pid
        or stats["version"] != version
        or stats["domains_live"] != 0
        or any(d["reaped"] is not True or type(d["exit_code"]) is not int for d in domains)
        or report["unhandled_policy"] != []
        or report["errors"] != []
    ):
        raise RuntimeError("原生内核最终记录与关机回执不符")
