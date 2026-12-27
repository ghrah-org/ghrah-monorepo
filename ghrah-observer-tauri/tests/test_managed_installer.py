# SPDX-License-Identifier: Apache-2.0
"""在隔离的 Linux 用户目录和显示环境中执行联合升级与进程中断恢复。"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(
    sys.platform != "linux" or not os.getenv("GHRAH_DESKTOP_TRANSITION"),
    reason="需要已核验的桌面更新制品、可回退的两份组合和图形会话",
)
def test_joint_update_after_process_exit(tmp_path):
    inputs = json.loads(Path(os.environ["GHRAH_DESKTOP_TRANSITION"]).read_bytes())
    app = Path(inputs["app"])
    launcher = Path(__file__).resolve().parents[1] / "packaging/desktop_update.py"
    env = dict(os.environ, HOME=str(tmp_path), XDG_DATA_HOME=str(tmp_path))
    state = tmp_path / "ghrah-observer-desktop/state"
    root = state / "instances/desktop"
    python = app / "bin/python"
    command = [python, "-I", "-B", launcher, "--app", app]
    options = [
        "--host",
        inputs["host"],
        inputs["host_sha256"],
        "--base",
        inputs["base"],
        inputs["base_sha256"],
        "--plan",
        inputs["plan"],
        "--index",
        inputs["old_index"],
        "--index",
        inputs["index"],
    ]

    def run(*args):
        return json.loads(subprocess.check_output([*command, *args], env=env, timeout=360))

    subprocess.run([app / "ghrah-desktop", "--install"], env=env, check=True, timeout=180)
    old = (root / "current").resolve()
    config = root / "distro.toml"
    original = config.read_bytes()
    document = tmp_path / "九夏文稿.txt"
    document.write_bytes("旧稿\r\n".encode("utf-8-sig"))
    digest = hashlib.sha256(document.read_bytes()).hexdigest()
    preview = run("preview", *options)
    assert preview["requires_stop"] and preview["rollback"] == "verify-data"
    assert not (state / "desktop-update.json").exists()
    # 候选服务和原生页面都已就绪。这时模拟外部启动器在确认之前被终止。
    interrupt = """
import os,sys
sys.path.insert(0, sys.argv.pop(1))
import desktop_update as update
request = update.Session.update
def interrupted(self,*args):
    if "--confirm" in args:
        os._exit(77)
    return request(self,*args)
update.Session.update = interrupted
update.main()
"""
    try:
        result = subprocess.run(
            [
                python,
                "-I",
                "-B",
                "-c",
                interrupt,
                launcher.parent,
                "--app",
                app,
                "apply",
                "--saved",
                "--operation",
                "interrupt",
                *options,
            ],
            env=env,
            timeout=360,
        )
        assert result.returncode == 77
        assert (root / "current").resolve() != old
        assert run("status")["pending"]["operation"] == "interrupt"
        recovery = run("recover", "--saved", "--operation", "interrupt")
        assert recovery["receipt"]["state"] == "restored"
        assert run("status")["active"] == preview["before"]
        assert (root / "current").resolve() == (root / "last-good").resolve() == old
        applied = run("apply", "--saved", "--operation", "retry", *options)
        assert applied["receipt"]["state"] == "confirmed"
        assert (root / "current").resolve().name == applied["after"]["generation"]
        assert run("apply", "--saved", "--operation", "retry", *options) == applied
        assert config.read_bytes() == original and old.exists()
        assert hashlib.sha256(document.read_bytes()).hexdigest() == digest
    finally:
        pending = run("status")["pending"]
        if pending:
            run("recover", "--saved", "--operation", pending["operation"])
        run("stop")
