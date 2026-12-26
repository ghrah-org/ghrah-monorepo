# SPDX-License-Identifier: Apache-2.0
"""对受信的本地安装器执行冷安装、重装、启动与停机验收。"""

import json
import os
import subprocess
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import pytest


@pytest.mark.skipif(not os.getenv("GHRAH_DESKTOP_INSTALLER"), reason="需指定本机可信安装器")
def test_cold_install_and_reopen(tmp_path):
    installer = Path(os.environ["GHRAH_DESKTOP_INSTALLER"]).resolve(strict=True)
    data = tmp_path / "user data"
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}

    def run(*args):
        return subprocess.check_output(args, env=env, cwd=tmp_path, timeout=210)

    run(installer, "--install-only")
    base = data / "ghrah-observer-desktop"
    (launcher,) = base.glob("*/ghrah-desktop")
    root = launcher.parent
    current = base / "state/instances/desktop/current"
    original = current.lstat()
    assert (current / "env/.venv/bin/python").resolve().is_relative_to(root / "python")
    assert json.loads(run(launcher, "--status"))["data"]["state"] == "stopped"
    assert str(launcher) in (data / "applications/org.ghrah.observer.desktop.desktop").read_text()

    def connect():
        return json.loads(run(root / "bin/python", "-I", "-B", root / "runtime.py", "open"))["data"]

    try:
        first = connect()
        assert first["state"] == "running"
        url = first["addresses"]["observer"] + "/desktop"
        with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
            assert response.status == 200 and response.url == url
        run(installer, "--install-only")
        second = connect()
        assert first["pid"] == second["pid"]
        assert first["generation"] == second["generation"]
        assert current.lstat().st_ino == original.st_ino
        assert current.lstat().st_mtime_ns == original.st_mtime_ns
    finally:
        assert json.loads(run(launcher, "--stop"))["data"]["state"] == "stopped"
    try:
        restarted = connect()
        assert restarted["generation"] == first["generation"]
        assert restarted["state"] == "running"
    finally:
        assert json.loads(run(launcher, "--stop"))["data"]["state"] == "stopped"


@pytest.mark.skipif(
    not (os.getenv("GHRAH_DESKTOP_PREVIOUS") and os.getenv("GHRAH_DESKTOP_INSTALLER")),
    reason="需指定前后两版可信安装器",
)
def test_upgrade_retains_instance_and_snapshot(tmp_path):
    previous = Path(os.environ["GHRAH_DESKTOP_PREVIOUS"]).resolve(strict=True)
    installer = Path(os.environ["GHRAH_DESKTOP_INSTALLER"]).resolve(strict=True)
    data = tmp_path / "user data"
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}

    def run(*args):
        return subprocess.check_output(args, env=env, cwd=tmp_path, timeout=360)

    run(previous, "--install-only")
    base = data / "ghrah-observer-desktop"
    inst = base / "state/instances/desktop"
    old = (inst / "current").resolve(strict=True)
    config = inst / "distro.toml"
    custom = config.read_bytes().replace(b"snapshot_keep = 3", b"snapshot_keep = 4")
    config.write_bytes(custom)
    doc = inst / "data/用户 文档.txt"
    doc.write_bytes(b"old user content")
    run(installer, "--install-only")
    current = (inst / "current").resolve(strict=True)
    assert old != current and old.is_dir()
    assert config.read_bytes() == custom
    (snapshot,) = (inst / "snapshots").glob("*/META.toml")
    assert (
        (snapshot.parent / "data" / doc.name).read_bytes()
        == doc.read_bytes()
        == b"old user content"
    )
    python = (current / "env/.venv/bin/python").resolve()
    (root,) = [d for d in base.iterdir() if python.is_relative_to(d / "python")]
    assert str(root) in (data / "applications/org.ghrah.observer.desktop.desktop").read_text()
    try:
        started = json.loads(run(root / "bin/python", "-I", "-B", root / "runtime.py", "open"))
        assert started["data"]["generation"] == current.name
        assert started["data"]["init"]["live"]
        assert config.read_bytes() == custom and doc.read_bytes() == b"old user content"
    finally:
        run(root / "ghrah-desktop", "--stop")
    run(installer, "--install-only")
    assert list((inst / "snapshots").glob("*/META.toml")) == [snapshot]
