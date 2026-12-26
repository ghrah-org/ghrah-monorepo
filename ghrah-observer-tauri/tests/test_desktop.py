# SPDX-License-Identifier: Apache-2.0
"""核验桌面导出边界与专用实例生命周期，无需 Rust 或运行中的系统。"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, call

import pytest

APP = Path(__file__).resolve().parents[1]
SCRIPT = APP.parent / "scripts/export_desktop.py"
SPEC = APP.parent / "observer-desktop.toml"


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


export = _load(SCRIPT)
runtime = _load(APP / "packaging/runtime.py")
bundle = _load(APP / "packaging/bundle.py")


def test_browser_requires_no_toolchain(tmp_path):
    env = dict(os.environ, PATH=str(tmp_path))
    result = subprocess.check_output([sys.executable, SCRIPT, "list"], env=env)
    assert json.loads(result)["default"] == "browser"
    subprocess.run([sys.executable, SCRIPT, "check"], env=env, check=True)
    for target in ("tauri", "unknown"):
        result = subprocess.run(
            [sys.executable, SCRIPT, "check", "--target", target], env=env, capture_output=True
        )
        assert result.returncode == 2
        if target == "tauri" and sys.platform == "linux":
            assert b"cargo" in result.stderr


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"browser"', '"native"'),
        ("targets.tauri", "targets.extra"),
        ("linux-x86_64", "windows-x86_64"),
        ("/desktop", "//example.org"),
        ("/desktop", "/"),
        ("schema = 1", "schema = true"),
        ("schema = 1", "schema = 1\nextra = true"),
        ("ghrah-observer-tauri", "other"),
    ],
)
def test_manifest_rejects_unknown_inputs(tmp_path, old, new):
    path = tmp_path / "desktop.toml"
    path.write_text(SPEC.read_text().replace(old, new))
    with pytest.raises(ValueError):
        export.targets(path)


def _status(state="running", generation="current"):
    return {
        "schema": 1,
        "scope": "user",
        "data": {
            "state": state,
            "name": "desktop",
            "generation": generation,
            "installation": {"state": "ready", "generation": generation},
            "init": {"live": True},
            "addresses": {"observer": "http://127.0.0.1:4112"},
        },
    }


def test_install_and_same_generation_reuse(tmp_path, monkeypatch):
    check = {"data": {"current": "new", "candidate": "new"}}
    cli = Mock(
        side_effect=[_status("installed"), _status("stopped"), _status(generation="new"), check]
    )
    monkeypatch.setattr(runtime, "_cli", cli)
    runtime.install(tmp_path)
    (tmp_path / "instances/desktop").mkdir(parents=True)
    assert runtime.install(tmp_path)["data"]["generation"] == "new"
    assert cli.call_args_list == [
        call(tmp_path, "install", "--release", str(runtime.ROOT / "release")),
        call(tmp_path, "status"),
        call(tmp_path, "status"),
        call(tmp_path, "update", "--release", str(runtime.ROOT / "release"), "--check"),
    ]


def _release(path, revision, version="0.3.0-alpha.1", target="windows-amd64"):
    path.mkdir(parents=True, exist_ok=True)
    profile = {"id": "ghrah", "version": version, "revision": revision}
    plan = {
        "id": "ghrah",
        "schema": 3,
        "boot": ["observer"],
        "version": version,
        "target": target,
        "assembly": {"profile": profile},
    }
    (path / "runtime-plan.json").write_text(json.dumps(plan))


@pytest.mark.parametrize(
    "revision,target", [(4, "windows-amd64"), (5, "windows-amd64"), (6, "linux-x86_64")]
)
def test_upgrade_rejects_rollback_rebuild_and_other_platform(tmp_path, revision, target):
    _release(tmp_path / "current", 5)
    _release(tmp_path / "release", revision, target=target)
    with pytest.raises(ValueError, match="降级"):
        runtime._check_upgrade(tmp_path / "current", tmp_path / "release")


def test_upgrade_checks_state_and_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "ROOT", tmp_path)
    _release(tmp_path / "instances/desktop/current", 5)
    _release(tmp_path / "release", 7)
    check = {"data": {"current": "current", "candidate": "next"}}
    cli = Mock(
        side_effect=[
            _status(),
            check,
            _status("stopped"),
            check,
            _status(generation="next"),
            _status(generation="wrong"),
        ]
    )
    monkeypatch.setattr(runtime, "_cli", cli)
    with pytest.raises(ValueError, match="停止"):
        runtime.install(tmp_path)
    assert cli.call_count == 2
    with pytest.raises(ValueError, match="回执"):
        runtime.install(tmp_path)
    assert cli.call_args_list[-2] == call(
        tmp_path, "update", "--release", str(tmp_path / "release")
    )


def test_windows_publish_restores_old_program_on_failure(tmp_path, monkeypatch):
    deploy = _load(APP / "packaging/windows_install.py")
    app, stage = tmp_path / "app", tmp_path / "stage"
    for root in (app, stage):
        root.mkdir()
        for name in deploy.MANAGED:
            (root / name).write_text(root.name)
    (app / "notes.txt").write_text("user")
    monkeypatch.setattr(deploy, "_verify", lambda path: None)

    def fail():
        assert (app / deploy.HOST).read_text() == "stage"
        raise OSError("空间不足")

    with pytest.raises(OSError, match="空间不足"):
        deploy._publish(stage, app, True, fail)
    assert all((app / name).read_text() == "app" for name in deploy.MANAGED)
    assert (app / "notes.txt").read_text() == "user"


def test_incomplete_installation_and_timeout_never_install(tmp_path, monkeypatch):
    (tmp_path / "instances/desktop").mkdir(parents=True)
    broken = _status("stopped")
    broken["data"]["installation"] = {"state": "incomplete"}
    cli = Mock(side_effect=[broken, TimeoutError(), broken])
    monkeypatch.setattr(runtime, "_cli", cli)
    with pytest.raises(ValueError):
        runtime.install(tmp_path)
    with pytest.raises(TimeoutError):
        runtime.install(tmp_path)
    with pytest.raises(ValueError):
        runtime.connect(tmp_path)
    assert cli.call_args_list == [call(tmp_path, "status")] * 3


def test_open_reuses_active_generation(tmp_path, monkeypatch):
    start = _status("starting")
    start["data"].pop("init")
    cli = Mock(side_effect=[_status("stopped"), start, _status(), _status()])
    monkeypatch.setattr(runtime, "_cli", cli)
    monkeypatch.setattr(runtime.time, "sleep", lambda _: None)
    assert runtime.connect(tmp_path) == runtime.connect(tmp_path)
    assert cli.call_args_list == [
        call(tmp_path, "status"),
        call(tmp_path, "start", "--version", "current"),
        call(tmp_path, "status"),
        call(tmp_path, "status"),
    ]


def test_reject_replaced_instance(tmp_path, monkeypatch):
    cli = Mock(side_effect=[_status("stopped"), _status(generation="replaced")])
    monkeypatch.setattr(runtime, "_cli", cli)
    with pytest.raises(ValueError):
        runtime.connect(tmp_path)


def test_tampered_host_fails_before_packaging(tmp_path):
    source = tmp_path / "host"
    dest = tmp_path / "out"
    source.mkdir()
    dest.mkdir()
    files = {}
    for name in ("ghrah-observer-tauri", "icon.png", "index.html"):
        path = source / name
        path.write_bytes(b"data")
        files[name] = bundle._digest(path)
    (source / "host.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "target": "tauri",
                "host": "ghrah-observer-tauri",
                "entry": "/desktop",
                "platform": "linux-x86_64",
                "files": files,
            }
        )
    )
    (source / "index.html").write_text("changed")
    with pytest.raises(ValueError, match="摘要"):
        bundle._host(source, dest)


def test_bundle_preserves_plan_and_rejects_links(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "packages").mkdir()
    for name in (
        "runtime-requirements.txt",
        "packages.toml",
        "distribution-inputs.json",
        "distribution-lock.json",
    ):
        (source / name).touch()
    plan = source / "runtime-plan.json"
    plan.write_text(
        json.dumps(
            {
                "kind": "runtime-plan",
                "schema": 3,
                "id": "ghrah",
                "target": "linux-x86_64",
                "boot": ["observer"],
                "system": {"python": bundle.platform.python_version()},
                "services": {"observer": {"settings": {"port": 4112}}},
            }
        )
    )
    bundle._release(source, tmp_path)
    assert (tmp_path / "release/runtime-plan.json").read_bytes() == plan.read_bytes()
    (source / "packages/extra").symlink_to(plan)
    with pytest.raises(ValueError):
        bundle._release(source, tmp_path)


def test_install_payload_rejects_corruption(tmp_path):
    payload = tmp_path / "payload"
    payload.mkdir()
    installer = tmp_path / "test.run"
    bundle._installer(payload, installer)
    with installer.open("ab") as stream:
        stream.write(b"changed")
    data = tmp_path / "user data"
    result = subprocess.run(
        [installer, "--install-only"],
        env=dict(os.environ, XDG_DATA_HOME=str(data)),
        capture_output=True,
    )
    assert result.returncode and "安装包校验失败" in result.stderr.decode()
    assert not list((data / "applications").iterdir())


@pytest.mark.parametrize(
    "options",
    [
        ["--platform", "windows-x86_64"],
        ["--platform", "windows-x86_64", "--host", ".", "--runtime", "."],
        ["--platform", "darwin-universal", "--runtime", "."],
        ["--platform", "linux-x86_64", "--runtime", "."],
    ],
)
def test_bundle_rejects_mixed_or_incomplete_inputs(tmp_path, options):
    dest = tmp_path / "out"
    result = subprocess.run(
        [sys.executable, SCRIPT, "bundle", "--target", "tauri", "--out", dest, *options],
        capture_output=True,
    )
    assert result.returncode == 2 and not dest.exists()


@pytest.mark.parametrize(
    "name", ["bin/../escape", "bin/fake:stream", "bin/$INSTDIR", "bin/aux.txt", "bin/uv.exe"]
)
def test_windows_payload_rejects_unsafe_names_or_changed_data(tmp_path, name):
    from zipfile import ZipFile

    client = _load(APP / "packaging/client.py")
    archive = tmp_path / "runtime.zip"
    with ZipFile(archive, "w") as z:
        z.writestr(
            "runtime.json",
            json.dumps({"schema": 1, "platform": "windows-x86_64", "files": {name: "0" * 64}}),
        )
        z.writestr(name, b"changed")
    with pytest.raises(ValueError, match="摘要" if name == "bin/uv.exe" else "非法"):
        client._runtime(archive, tmp_path)
    assert not (tmp_path / "runtime/escape").exists()


def test_windows_directory_accepts_only_matching_cache_files(tmp_path):
    import hashlib

    deploy = _load(APP / "packaging/windows_install.py")
    files = {}
    for name in deploy.MANAGED:
        if name not in {"runtime", "host.json"}:
            (tmp_path / name).write_bytes(b"host")
            if name != "Uninstall.exe":
                files[name] = hashlib.sha256(b"host").hexdigest()
    lib = tmp_path / "runtime/python/Lib"
    lib.mkdir(parents=True)
    (lib / "sample.py").write_bytes(b"source")
    manifest = tmp_path / "runtime/runtime.json"
    manifest.write_text(
        json.dumps({"files": {"python/Lib/sample.py": hashlib.sha256(b"source").hexdigest()}})
    )
    files["runtime/runtime.json"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    host = {
        "host": "ghrah-observer-tauri",
        "runtime_included": True,
        "platform": "windows-x86_64",
        "distribution": {"id": "ghrah"},
        "files": files,
    }
    (tmp_path / "host.json").write_text(json.dumps(host))
    cache = lib / "__pycache__"
    cache.mkdir()
    (cache / "sample.cpython-315.pyc").touch()
    deploy._verify(tmp_path)
    (cache / "unknown.cpython-315.pyc").touch()
    with pytest.raises(ValueError, match="额外文件"):
        deploy._verify(tmp_path)


def test_windows_rejects_different_install_path_before_update(tmp_path, monkeypatch):
    cli = Mock(return_value=_status("stopped"))
    monkeypatch.setattr(runtime, "_cli", cli)
    venv = tmp_path / "instances/desktop/current/env/.venv"
    venv.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(f"home = {tmp_path / 'old'}\n")
    with pytest.raises(ValueError, match="原目录"):
        runtime.preview(tmp_path, tmp_path / "other")
    assert cli.call_args_list == [call(tmp_path, "status")]
