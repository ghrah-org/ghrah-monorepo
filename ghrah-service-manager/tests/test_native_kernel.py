# SPDX-License-Identifier: Apache-2.0
"""发行图准入、握手最小权限和完整关机回执。"""

import asyncio
import hashlib
import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah_kernel.process_reconciliation import EXIT_ACK
from ghrah_kernel.snapshot_contract import SNAPSHOT_PAGES
from ghrah_service_manager import kernel_host, native_kernel
from ghrah_service_manager.kernel_entry import NativeKernelEntry
from ghrah_service_manager.manifest import Distribution
from ghrah_service_manager.package_runtime import NATIVE_PIN, NATIVE_SHA256


def _distribution(path):
    entry = NativeKernelEntry(path, NATIVE_PIN["version"], NATIVE_SHA256, "kernel-only")
    host = {"launches": [], "callers": {"control": {"principal": "init", "resolution_scope": None}}}
    return Distribution("release", (), {}, host, kernel=entry)


def test_native_requires_empty_graph(tmp_path):
    graph = _distribution(tmp_path / "host")
    native_kernel.check_graph(graph)
    graph.host["callers"]["control"]["resolution_scope"] = "extra"
    with pytest.raises(ValueError, match="空服务图"):
        native_kernel.check_graph(graph)
    graph.host["callers"]["control"]["resolution_scope"] = None
    graph.services["extra"] = object()
    with pytest.raises(ValueError, match="空服务图"):
        native_kernel.check_graph(graph)


@pytest.mark.skipif(sys.platform != "linux", reason="核对 Linux 进程映像")
@pytest.mark.parametrize(
    "fault",
    [
        "kernel_pid",
        "version",
        "principal",
        "domain_id",
        "proc_handle",
        "ns_root_handle",
        "resolution_scope",
        "supervision_events",
        SNAPSHOT_PAGES,
        EXIT_ACK,
        "domains",
        "policy_requests",
        "disconnected",
        "early_exit",
        "wrong_image",
        None,
    ],
)
async def test_management_session_fails_closed(fault, tmp_path):
    image = Path("/proc/self/exe").resolve()
    graph = _distribution(tmp_path / "other" if fault == "wrong_image" else image)
    process = SimpleNamespace(pid=os.getpid(), returncode=1 if fault == "early_exit" else None)
    session = {
        "kernel_pid": process.pid,
        "version": graph.version,
        "principal": "init",
        "domain_id": None,
        "proc_handle": "management-secret",
        "ns_root_handle": None,
        "resolution_scope": None,
        "session_id": "session-secret",
        "supervision_events": "events",
        SNAPSHOT_PAGES: True,
        EXIT_ACK: True,
    }
    snapshot = {"domains": [], "revision": 0, "policy_requests": []}
    if fault in session:
        session[fault] = {
            "proc_handle": "",
            "supervision_events": "",
            SNAPSHOT_PAGES: 1,
            EXIT_ACK: False,
        }.get(fault, "other")
    if fault in snapshot:
        snapshot[fault] = [{}]
    disconnected = asyncio.Event()
    if fault == "disconnected":
        disconnected.set()
    # 只用当前进程检验会话判断，真实原生程序由安装代联验覆盖。
    graph = replace(
        graph, kernel=replace(graph.kernel, sha256=hashlib.sha256(image.read_bytes()).hexdigest())
    )
    client = AsyncMock()
    client.hello.return_value = session
    client.process_snapshot.return_value = snapshot
    diagnostics = {}
    operation = kernel_host.handshake(graph, process, client, "token", disconnected, diagnostics)
    if fault:
        with pytest.raises(RuntimeError):
            await operation
        if fault in session:
            client.process_snapshot.assert_not_called()
    else:
        await operation
        assert diagnostics["handshake"]["domain_count"] == 0
        assert "secret" not in json.dumps(diagnostics)
        client.hello.assert_awaited_once_with("token", requires_ns_root=False, accept_exit_ack=True)


def test_final_record_must_match_shutdown_and_real_process(tmp_path):
    receipt = {"version": "release", "domain_count": 0}
    report = {
        "shutdown": receipt,
        "domains": [],
        "unhandled_policy": [],
        "errors": [],
        "stats": {"kernel_pid": 24, "version": "release", "domains_live": 0},
    }
    file = tmp_path / "kernel.json"
    file.write_text(json.dumps(report))
    native_kernel.check_report(tmp_path, 24, "release", receipt, empty=True)
    for change in ({"errors": ["failure"]}, {"shutdown": {}}, {"unhandled_policy": ["pending"]}):
        file.write_text(json.dumps(report | change))
        with pytest.raises(RuntimeError, match="关机回执"):
            native_kernel.check_report(tmp_path, 24, "release", receipt, empty=True)


@pytest.mark.parametrize("fault", [None, "scope", "caller", "root", "order", "launches", "unknown"])
def test_native_service_graph_admission(tmp_path, fault):
    base = _distribution(tmp_path / "kernel")
    graph = replace(
        base,
        kernel=replace(base.kernel, distribution_id="core-minimal"),
        initial=("names", "core"),
        names="names",
        services={"names": object(), "core": object()},
    )
    graph.host["callers"]["control"]["resolution_scope"] = "system"
    graph.host["launches"] = [{"key": key} for key in graph.services]
    if fault == "scope":
        graph.host["callers"]["control"]["resolution_scope"] = None
    elif fault == "caller":
        graph.host["callers"]["peer"] = {}
    elif fault == "root":
        graph = replace(graph, names=None)
    elif fault == "order":
        graph = replace(graph, initial=("core", "names"))
    elif fault == "launches":
        graph.host["launches"].append({"key": "core"})
    elif fault == "unknown":
        graph = replace(graph, kernel=replace(graph.kernel, distribution_id="other"))
    else:
        native_kernel.check_graph(graph)
        return
    with pytest.raises(ValueError):
        native_kernel.check_graph(graph)


def test_full_exit_records_outlive_summary_window(tmp_path):
    domains = [{"domain_id": str(i), "reaped": True, "exit_code": 0} for i in range(35)]
    domains[-1]["exit_code"] = -9
    receipt = {
        "version": "release",
        "domain_count": 35,
        "domains_truncated": True,
        "domains": domains[:32],
    }
    report = {
        "shutdown": receipt,
        "domains": domains,
        "stats": {"kernel_pid": 24, "version": "release", "domains_live": 0},
        "errors": [],
        "unhandled_policy": [],
    }
    path = tmp_path / "kernel.json"
    path.write_text(json.dumps(report))
    native_kernel.check_report(tmp_path, 24, "release", receipt, empty=False)
    with pytest.raises(RuntimeError):
        native_kernel.check_report(tmp_path, 24, "release", receipt, empty=True)
    for field in ({"reaped": False}, {"exit_code": None}, {"domain_id": "1"}):
        path.write_text(json.dumps(report | {"domains": [*domains[:-1], domains[-1] | field]}))
        with pytest.raises(RuntimeError):
            native_kernel.check_report(tmp_path, 24, "release", receipt, empty=False)


async def test_boot_failure_keeps_physical_shutdown_evidence():
    from ghrah_service_manager.runtime import _close_system

    client = AsyncMock()
    client.session = {}
    client.shutdown.return_value = {
        "clean": True,
        "children_reaped": True,
        "unfinished": [],
        "domain_count": 3,
        "stats": {"domains_live": 0},
    }
    process = SimpleNamespace(wait=AsyncMock(return_value=0))
    manager = SimpleNamespace(
        begin_shutdown=lambda: None, shutdown=AsyncMock(return_value=["names"])
    )
    verified = []
    with pytest.raises(RuntimeError, match="ACCESS_DENIED"):
        await _close_system(
            manager,
            client,
            process,
            failure=RuntimeError("ACCESS_DENIED"),
            verify_shutdown=verified.append,
        )
    assert verified == [client.shutdown.return_value]
