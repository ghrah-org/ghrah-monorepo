# SPDX-License-Identifier: Apache-2.0
"""独立宿主制品、停机与跨进程恢复的回归测试。"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

PACKAGING = Path(__file__).resolve().parents[1] / "packaging"
sys.path.insert(0, str(PACKAGING))
try:
    import desktop_payload as payload
    import desktop_session as session
    import desktop_update as update
    import runtime
finally:
    sys.path.pop(0)


@pytest.fixture
def artifact(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / session.BINARY).write_bytes(b"host 1")
    (source / "WebView2Loader.dll").write_bytes(b"test")
    folder = tmp_path / "input"
    payload.export(folder, payload.target(), "host", source, None)
    pin = payload.sha(folder / "part.json")
    return folder, pin


def test_stage_revalidates_without_overwriting_locked_slot(artifact, tmp_path):
    folder, pin = artifact
    state = tmp_path / "state"
    item = payload.verify(folder, "host", pin)
    payload.stage(state, folder, "host", item)
    dest = payload.slot(state, "host", pin)
    binary = dest / "payload" / session.BINARY
    payload.stage(state, folder, "host", item)
    assert binary.read_bytes() == b"host 1"
    binary.write_bytes(b"changed")
    with pytest.raises(ValueError, match="清单"):
        payload.stage(state, folder, "host", item)
    assert binary.read_bytes() == b"changed"


def test_manifest_digest_and_platform_are_both_required(artifact):
    folder, pin = artifact
    path = folder / "part.json"
    manifest = json.loads(path.read_bytes())
    manifest["platform"] = "other"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="摘要"):
        payload.verify(folder, "host", pin)
    with pytest.raises(ValueError, match="兼容"):
        payload.verify(folder, "host", payload.sha(path))


def test_extra_executable_or_link_cannot_enter_slot(artifact, tmp_path):
    folder, pin = artifact
    extra = folder / "payload/more"
    extra.write_bytes(b"extra")
    with pytest.raises(ValueError):
        payload.verify(folder, "host", pin)
    extra.unlink()
    if sys.platform == "linux":
        extra.symlink_to(tmp_path)
        with pytest.raises(ValueError, match="越界"):
            payload.verify(folder, "host", pin)


def test_only_known_interpreter_caches_are_quarantined(tmp_path):
    lib = tmp_path / "payload/python/Lib"
    lib.mkdir(parents=True)
    (lib / "site.py").write_bytes(b"")
    files, size = payload._inventory(tmp_path / "payload", payload.target())
    path = tmp_path / "part.json"
    path.write_text(
        json.dumps(
            dict(
                schema=1,
                part="base",
                identity={},
                platform=payload.target(),
                contract=payload.CONTRACT,
                files=files,
                size=size,
            )
        )
    )
    pin = payload.sha(path)
    cache = lib / "__pycache__/site.cpython-315.pyc"
    cache.parent.mkdir()
    cache.write_bytes(b"not trusted")
    with pytest.raises(ValueError, match="清单"):
        payload.verify(tmp_path, "base", pin)
    payload.verify(tmp_path, "base", pin, installed=True)
    assert not cache.exists()
    assert next(tmp_path.glob("cache-*/0")).read_bytes() == b"not trusted"
    (cache.parent / "unknown.cpython-315.pyc").touch()
    with pytest.raises(ValueError, match="清单"):
        payload.verify(tmp_path, "base", pin, installed=True)


@pytest.mark.parametrize(
    "args",
    [
        ["apply"],
        ["recover", "--operation", "previous"],
        ["apply", "--saved", "--operation", "com1"],
    ],
)
def test_no_stop_without_user_confirmation_or_valid_operation(tmp_path, args):
    proc = subprocess.run(
        [sys.executable, "-I", PACKAGING / "desktop_update.py", "--app", tmp_path, *args],
        capture_output=True,
    )
    assert proc.returncode == 2
    assert "--saved" in proc.stderr.decode("utf8")


@pytest.mark.parametrize("state", ["starting", "stopping", "failed", "legacy"])
def test_never_stop_an_uncertain_instance(monkeypatch, tmp_path, state):
    stop = Mock()
    monkeypatch.setattr(runtime, "stop", stop)
    data = {"state": state, "installation": {"state": "ready", "generation": "g"}}
    instance = SimpleNamespace(status=lambda: {"data": data}, state=tmp_path)
    with pytest.raises(ValueError, match="停机"):
        session.stopped(instance, {"g"})
    stop.assert_not_called()


def test_window_defers_update_before_staging(monkeypatch, tmp_path):
    monkeypatch.setitem(
        sys.modules,
        "psutil",
        SimpleNamespace(process_iter=lambda *a: [SimpleNamespace(info={"name": session.BINARY})]),
    )
    with pytest.raises(ValueError, match="保存"):
        update._apply(
            tmp_path,
            tmp_path / "doc",
            {},
            SimpleNamespace(operation="test"),
            {"operation": "test", "before": 1, "after": 2},
            {},
        )
    assert not list(tmp_path.iterdir())


def test_active_or_incomplete_desktop_protects_original_media(tmp_path):
    path = tmp_path / "desktop-update.json"
    runtime.check_media(tmp_path)
    for data in [{"pending": {"operation": "one"}}, {"pending": None, "active": {"host": 1}}]:
        update._write(path, data)
        with pytest.raises(ValueError, match="接管"):
            runtime.check_media(tmp_path)


@pytest.fixture
def interrupted(tmp_path, monkeypatch):
    before, after = ({"generation": g, "host": g, "base": g} for g in ("a", "b"))
    preview = dict(baseline="a", candidate="b", configuration={}, source_sha256="index")
    pending = dict(operation="test", before=before, after=after, was_running=True, packages=preview)
    doc = dict(active=before, pending=pending, history={})
    path = tmp_path / "desktop-update.json"
    update._write(path, doc)
    latest = tmp_path / "instances/desktop/.local-update.json"
    latest.parent.mkdir(parents=True)
    update._write(latest, {"operation": "test"})
    cli = Mock()
    cli.status.return_value = {"data": {"state": "running"}}
    monkeypatch.setattr(update, "Session", lambda *args: cli)
    monkeypatch.setattr(update, "stopped", Mock())
    monkeypatch.setattr(update, "_generation", lambda state: "a")
    return path, doc, cli, dict(preview, operation="test")


def test_interrupted_validation_uses_original_operation(interrupted):
    path, doc, cli, result = interrupted
    cli.update.side_effect = [dict(result, state="validating"), dict(result, state="restored")]
    restored = update._recover(path.parent, path.parent, path, doc)
    assert restored["state"] == "restored"
    cli.update.assert_called_with("--operation", "test", "--recover")
    cli.desktop.assert_called_once_with("a", probe=True)
    assert json.loads(path.read_bytes())["active"] == doc["active"]


def test_confirmed_system_only_completes_desktop_commit(interrupted):
    path, doc, cli, result = interrupted
    cli.update.return_value = dict(result, state="confirmed")
    after = doc["pending"]["after"]
    update._recover(path.parent, path.parent, path, doc)
    cli.update.assert_called_once_with("--operation", "test")
    cli.desktop.assert_called_once_with("b", probe=True)
    assert json.loads(path.read_bytes())["active"] == after


def test_cannot_restore_another_operation_or_unknown_data(interrupted):
    path, doc, cli, result = interrupted
    original = path.read_bytes()
    cli.update.return_value = dict(result, state="validating", operation="other")
    with pytest.raises(ValueError, match="身份"):
        update._recover(path.parent, path.parent, path, doc)
    cli.update.return_value = dict(result, state="manual")
    with pytest.raises(ValueError, match="尚未确认"):
        update._recover(path.parent, path.parent, path, doc)
    assert path.read_bytes() == original
    cli.desktop.assert_not_called()


def test_amd64_plan_maps_to_windows_host_without_changing_its_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(update, "_generation", lambda _: "a")
    monkeypatch.setattr(update, "target", lambda: "windows-x86_64")
    plan = tmp_path / "runtime-plan.json"
    raw = json.dumps(
        dict(target="windows-amd64", system={"python": "3.15.2"}, packages={"ghrah-observer": {}})
    ).encode()
    plan.write_bytes(raw)
    cli = Mock()
    cli.status.return_value = {
        "data": {"state": "stopped", "installation": {"state": "ready", "generation": "a"}}
    }
    cli.update.return_value = dict(
        baseline=dict(generation="a"),
        candidate=dict(generation="b"),
        space_bytes={},
        rollback="verify-data",
    )
    monkeypatch.setattr(update, "Session", lambda *args: cli)
    args = SimpleNamespace(
        app=tmp_path, operation="test", plan=plan, index=[], host=None, base=None
    )
    doc = dict(active=dict(host=1, base=1, generation="a"))
    record, _ = update._plan(tmp_path, doc, args)
    assert record["requires_stop"] and plan.read_bytes() == raw
    plan.write_bytes(raw.replace(b"windows-amd64", b"linux-x86_64"))
    with pytest.raises(ValueError, match="不兼容"):
        update._plan(tmp_path, doc, args)


def test_untrusted_requirement_file_does_not_start_uv(tmp_path):
    (tmp_path / "runtime-requirements.txt").write_bytes(b"not the preview")
    with pytest.raises(ValueError, match="依赖文件"):
        session.Session.check_wheels(Mock(), tmp_path / "runtime-plan.json", "a" * 64)
