# SPDX-License-Identifier: Apache-2.0
"""用真实发布代验证 Init、Observer 与 Subject Project。"""

import json
import os
import selectors
import shutil
import signal
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request, urlopen

import pytest


@pytest.fixture
def release() -> Path:
    value = os.environ.get("GHRAH_SUBJECT_PROJECT_PLAN")
    if not value:
        pytest.skip("需要 GHRAH_SUBJECT_PROJECT_PLAN 指向已构建且已安装 wheel 的发布代")
    return Path(value)


def _event(process: subprocess.Popen[bytes]) -> dict:
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if not selector.select(timeout=30):
            pytest.fail("未收到 Init 生命周期回执")
        line = process.stdout.readline()
    if not line:
        pytest.fail(process.stderr.read().decode())
    return json.loads(line)


@contextmanager
def _init(plan: Path, directory: Path) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    control = directory / "init.sock"
    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ghrah_service_manager",
            "--runtime-plan",
            str(plan),
            "--data-root",
            str(directory / "data"),
            "--instance-root",
            str(directory),
            "--control-socket",
            str(control),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        env={
            key: value for key, value in os.environ.items() if not key.startswith("GHRAH_SUBJECT_")
        },
    ) as process:
        try:
            yield process, control
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def _disable_names(control: Path) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        connection.connect(str(control))
        connection.sendall(b'{"version":2,"action":"disable","service":"names"}\n')
        with connection.makefile("rb") as stream:
            return json.loads(stream.readline())


def _http(url: str, path: str, body: dict | None = None) -> bytes:
    request = Request(
        url + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        return response.read()


def _assert_reaped(ready: dict, control: Path) -> None:
    for pid in [ready["kernel_pid"], *(s["pid"] for s in ready["services"].values())]:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    assert not control.exists()


def test_subject_project_release_starts_serves_and_stops(release, tmp_path):
    with _init(release, tmp_path) as (process, control):
        ready = _event(process)
        assert ready["event"] == "ready", ready
        assert ready["service_count"] == 3
        assert set(ready["services"]) == {"names", "observer", "subject"}
        url = ready["services"]["observer"]["details"]["observer_url"]
        assert _http(url, "/shell/app.js")
        assert _http(url, "/shell/theme.css")
        assert _http(url, "/components/subject/project.js")
        listed = json.loads(_http(url, "/api/subject/project/project-list", {}))
        assert listed["items"] == []
        _http(
            url,
            "/api/subject/project/project-create",
            {"name": "发布代验收 Project", "request_id": "release-test"},
        )
        listed = json.loads(_http(url, "/api/subject/project/project-list", {}))
        assert [item["name"] for item in listed["items"]] == ["发布代验收 Project"]
        refused = _disable_names(control)
        assert refused["ok"] is False and "必需的引导服务" in refused["error"]
        process.send_signal(signal.SIGTERM)
        stopped = _event(process)
        assert stopped["event"] == "stopped", stopped
        assert stopped["services_stopped"] == ["subject", "observer", "names"]
        assert stopped["service_count"] == 0 and stopped["kernel_exit_code"] == 0
        assert process.wait(timeout=5) == 0
        _assert_reaped(ready, control)


def test_subject_project_loses_names_and_reaps_whole_system(release, tmp_path):
    with _init(release, tmp_path) as (process, control):
        ready = _event(process)
        assert ready["event"] == "ready", ready
        os.kill(ready["services"]["names"]["pid"], signal.SIGKILL)
        failed = _event(process)
        assert failed["event"] == "failed", failed
        assert "命名根意外退出" in failed["error"]
        if json.loads(release.read_bytes())["schema"] == 4:
            assert failed["phase"] == "running" and failed["kernel"]["backend"] == "rust"
            assert failed["clean"] and failed["children_reaped"] and failed["domains_live"] == 0
        assert failed["kernel_exit_code"] == 0
        assert process.wait(timeout=5) == 1
        _assert_reaped(ready, control)


def _write_changed_plan(path: Path, plan: dict) -> None:
    """更新描述自身的摘要，确保反例真正进入服务契约复核。"""
    if plan["schema"] in (3, 4):
        from ghrah_service_manager.package_runtime import fingerprint

        plan["source_commit"] = fingerprint({k: v for k, v in plan.items() if k != "source_commit"})
    path.write_text(json.dumps(plan), encoding="utf-8")


def test_subject_project_rejects_a_modified_artifact_before_launch(release, tmp_path):
    copied = tmp_path / "tampered"
    shutil.copytree(release.parent, copied, symlinks=True)
    plan = json.loads(release.read_bytes())
    asset = copied / plan["observer_publications"]["subject"]["assets"] / "project.js"
    with asset.open("ab") as stream:
        stream.write(b"\n/* modified */")
    with _init(copied / release.name, tmp_path) as (process, control):
        failed = _event(process)
        assert failed["event"] == "failed" and failed["phase"] == "manifest", failed
        diagnostic = (
            "运行代文件、大小、模式或摘要不符"
            if plan["schema"] in (3, 4)
            else "制品内容、权限或摘要不一致"
        )
        assert diagnostic in failed["error"]
        assert "kernel_pid" not in failed and not control.exists()
        assert process.wait(timeout=5) == 1


def test_subject_project_rejects_an_invalid_names_role_before_launch(release, tmp_path):
    copied = tmp_path / "wrong-names"
    shutil.copytree(release.parent, copied, symlinks=True)
    changed = copied / release.name
    plan = json.loads(changed.read_text())
    plan["system"]["names"] = "observer"
    _write_changed_plan(changed, plan)
    with _init(changed, tmp_path) as (process, control):
        failed = _event(process)
        assert failed["event"] == "failed" and failed["phase"] == "manifest", failed
        expected = "system.kernel" if plan["schema"] == 4 else "system.names"
        assert expected in failed["error"]
        assert "kernel_pid" not in failed and not control.exists()
        assert process.wait(timeout=5) == 1


@pytest.mark.parametrize(
    "field", ["provider", "kind", "entry.module", "actions", "contract", "descriptor"]
)
def test_reject_definition_drift_before_launch(release, tmp_path, field):
    """定义文件和摘要不变，仅修改计划，验证预检和正常启动均拒绝。"""
    from ghrah_service_manager.runtime_plan import load_runtime_plan

    folder = tmp_path / "changed"
    shutil.copytree(release.parent, folder, symlinks=True)
    path = folder / release.name
    plan = json.loads(path.read_bytes())
    service = plan["services"]["subject"]
    if field == "descriptor":
        routes = plan["observer_publications"]["subject"]["descriptor"]["routes"]
        routes[0]["path"] = "/different"
    elif field == "actions":
        service["schemes"]["project"]["actions"].append("unexpected")
    elif field == "contract":
        service["schemes"]["project"]["contract"] = "other/v1"
    elif field == "entry.module":
        service["entry"]["module"] = "other"
    else:
        service[field] = "other"
    _write_changed_plan(path, plan)
    with pytest.raises(ValueError, match=field):
        load_runtime_plan(path, data_root=tmp_path / "data", instance_root=tmp_path)
    with _init(path, tmp_path) as (process, control):
        failed = _event(process)
        assert failed["event"] == "failed" and failed["phase"] == "manifest", failed
        assert "subject" in failed["error"] and field in failed["error"]
        assert "kernel_pid" not in failed and not control.exists()
        assert process.wait(timeout=5) == 1
