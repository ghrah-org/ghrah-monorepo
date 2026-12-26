# SPDX-License-Identifier: Apache-2.0
"""用两批已复装的受信发行物验证最小版进程监督、拒权与显式换代。"""

import argparse
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

import tomlkit
from build_package_releases import build
from manifest_release import _sha
from mei.package_runtime import NATIVE_SHA256
from package_audit import audit_kernel_pair

NAME = "core-minimal"
AGENT = "minimal-agent"


def _denied(batch: Path, work: Path) -> Path:
    """只撤掉一项启动动作，保留原制品并重新生成组合与运行计划。"""
    release = batch / "releases" / NAME
    layout = tomlkit.parse((release / "packages.toml").read_text())
    (rule,) = layout["access"]
    assert rule["subject"] == AGENT and rule["resource"] == "core-abilities"
    rule["actions"].remove("agent_start")
    file = work / "denied.toml"
    file.write_text(tomlkit.dumps(layout))
    pins = json.loads((release / "distribution-lock.json").read_bytes())["members"]
    archives = [batch / "members/pool" / (p["sha256"] + ".ghpkg") for p in pins]
    profile = json.loads((batch / "instances" / NAME / "current/runtime-plan.json").read_bytes())
    build(work / "denied", archives, [file], profile["assembly"]["profile"]["revision"] + 1)
    return work / "denied/releases" / NAME


def _parent(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])


def _reaped(pids: list[int]) -> None:
    for _ in range(100):
        if not any(Path(f"/proc/{pid}").exists() for pid in pids):
            return
        time.sleep(0.05)
    raise RuntimeError(f"未能确认旧进程退出 {pids}")


class Switch:
    """只操作本次新建的隔离安装域，不直接写入指针、开机意图或业务数据库。"""

    def __init__(self, cli: Path, work: Path):
        self.cli = cli
        self.work = work
        self.instance = work / "instances" / NAME
        self.current = self.instance / "current"
        self.good = self.instance / "last-good"
        self.data = self.instance / "data"
        self.env = dict(
            os.environ, HOME=str(work), GHRAH_HOME=str(self.instance.parent), UV_OFFLINE="1"
        )
        for key in ("VIRTUAL_ENV", "PYTHONPATH", "GHRAH_MONOREPO_ROOT"):
            self.env.pop(key, None)
        self.records = []
        self.agent = self.branch = self.database = None

    def command(self, action: str, *args: str, service: bool = False, reject: bool = False) -> dict:
        """检查命令结果，仅保留与本轮判断有关的诊断。"""
        command = ["service", action] if service else ["distro", action, NAME]
        document = service or action != "stop"
        result = subprocess.run(
            [self.cli, *command, *args, *(["--json"] if document else [])],
            cwd=self.work,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=120,
        )
        if reject:
            assert result.returncode and "Traceback" not in result.stderr
            return {"error": json.loads(result.stdout)["diagnostics"]}
        assert result.returncode == 0, (action, result.stdout, result.stderr)
        data = json.loads(result.stdout)["data"] if document else {}
        if service:
            assert data["instance"] == NAME
            return data["result"]
        return data

    def select(self, release: Path) -> Path:
        """显式选择，检查指针和计划，禁止更新时顺带启动。"""
        result = self.command(
            "update" if self.current.exists() else "install", "--release", str(release)
        )
        target = self.current.resolve(strict=True)
        assert target.name == result["generation"] and result["started"] is False
        assert _sha(target / "runtime-plan.json") == _sha(release / "runtime-plan.json")
        return target

    def launch(self, failure: bool = False) -> dict:
        """等待正式 CLI 的就绪或失败终态。"""
        launch = self.command("start")
        for _ in range(150):
            row = self.command("status")
            if (
                row["state"] == "failed"
                or row["state"] == "running"
                and row.get("init", {}).get("live")
            ):
                assert row["generation"] == launch["generation"] == self.current.resolve().name
                assert row["state"] == ("failed" if failure else "running"), row.get("error")
                return row
            time.sleep(0.1)
        raise TimeoutError("启动未返回预期状态")

    def supervise(self, services: dict) -> int:
        """重复启动保持同一服务，强杀后只重开故障服务并重新取得对业务对象的访问。"""
        original = services[AGENT]
        again = self.command("start", AGENT, service=True)
        assert not again["changed"] and again["pid"] == original["pid"]
        assert again["instance_id"] == original["instance_id"]
        with os.fdopen(os.pidfd_open(again["pid"]), "rb") as handle:
            assert _parent(again["pid"]) == _parent(services["names"]["pid"])
            signal.pidfd_send_signal(handle.fileno(), signal.SIGKILL)
        for _ in range(80):
            state = self.command("status", service=True)
            if state[AGENT]["phase"] == "failed":
                break
            time.sleep(0.1)
        else:
            raise TimeoutError("未观察到意外退出")
        assert "-9" in state[AGENT]["error"] and state[AGENT]["pid"] is None
        _reaped([again["pid"]])
        restored = self.command("start", AGENT, service=True)
        assert restored["changed"] and restored["phase"] == "ready"
        assert restored["pid"] != again["pid"] and restored["instance_id"] != again["instance_id"]
        assert restored["details"] == original["details"]
        after = self.command("status", service=True)
        for key in ["names", "core-abilities"]:
            assert after[key]["pid"] == services[key]["pid"]
        self.records.append(
            {
                "duplicate": again["pid"],
                "failure": state[AGENT]["error"],
                "reopened": restored["pid"],
            }
        )
        return restored["pid"]

    def reconcile(self) -> None:
        """停机后只读核对创建请求唯一性，确认没有使用其他数据根或重复创建。"""
        database = self.data / "managed-core/core.sqlite3"
        self.database = self.database or database.stat().st_ino
        assert self.database == database.stat().st_ino
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
            assert db.execute("SELECT agent_id, request_id FROM agent_creations").fetchall() == [
                (self.agent, "core-minimal-default")
            ]
            assert db.execute("SELECT agent_id FROM agents").fetchall() == [(self.agent,)]

    def exercise(self, backend: str, other: Path) -> None:
        """逐层核对真实父子关系、启动身份、持久意图及正常回收。"""
        row = self.launch()
        generation = self.current.resolve()
        assert self.good.resolve() == generation
        init = row["init"]
        services = init["services"]
        assert set(services) == {"names", "core-abilities", AGENT}
        kernel = init["kernel_pid"]
        manager = _parent(kernel)
        assert _parent(manager) == row["pid"]
        children = [s["pid"] for s in services.values()]
        assert all(_parent(pid) == kernel for pid in children)
        proc = Path("/proc") / str(kernel)
        image = (proc / "exe").resolve(strict=True)
        if backend == "rust":
            assert image == generation / "packages/ghrah-kernel-rs/bin/ghrah-kernel-rs"
            assert _sha(proc / "exe") == NATIVE_SHA256 == init["kernel"]["sha256"]
            assert init["handshake"]["management"] and not init["handshake"]["namespace_root"]
            replacement = self.supervise(services)
            assert _parent(replacement) == kernel
            children.append(replacement)
        else:
            assert image.samefile(generation / "env/.venv/bin/python")
            assert (proc / "cmdline").read_bytes().split(b"\0")[1:4] == [
                b"-m",
                b"ghrah_kernel",
                b"_kernel",
            ]
        rejected = self.command("update", "--release", str(other), reject=True)
        assert "仍在运行" in str(rejected) and self.current.resolve() == generation
        details = services[AGENT]["details"]
        self.agent = self.agent or details["agent_id"]
        self.branch = self.branch or details["branch_id"]
        assert (self.agent, self.branch) == (details["agent_id"], details["branch_id"])
        assert details["agent_instance_id"] not in [
            r.get("agent_instance_id") for r in self.records
        ]
        self.command("stop")
        assert self.command("status")["state"] == "stopped"
        tree = [row["pid"], manager, kernel, *children]
        _reaped(tree)
        self.reconcile()
        events = _events(row)
        assert [e["event"] for e in events] == ["ready", "stopped"] and events[-1][
            "kernel_exit_code"
        ] == 0
        if backend == "rust":
            assert (
                events[-1]["clean"]
                and events[-1]["children_reaped"]
                and events[-1]["domains_live"] == 0
            )
        self.records.append(
            {
                "generation": generation.name,
                "backend": backend,
                "exe": str(image),
                "reaped": tree,
                **details,
                "database_inode": self.database,
                "live_update_rejected": True,
            }
        )

    def verify(self, python: Path, rust: Path, denied: Path) -> None:
        """覆盖换代前损坏、部分服务启动后拒权和写入后的显式回切。"""
        original = self.select(python)
        self.exercise("python", rust)
        damaged = self.work / "damaged"
        shutil.copytree(rust, damaged)
        path = damaged / "packages/ghrah-kernel-rs/bin/ghrah-kernel-rs"
        path.write_bytes(path.read_bytes() + b"!")
        rejected = self.command("update", "--release", str(damaged), reject=True)
        assert "摘要不符" in str(rejected)
        assert self.current.resolve() == self.good.resolve() == original
        self.records.append({"damaged": rejected, "unchanged": original.name})
        failed = self.select(denied)
        row = self.launch(failure=True)
        (event,) = _events(row)
        assert event["event"] == "failed" and event["phase"] == "boot"
        assert event["kernel"]["backend"] == "rust" and "ACCESS_DENIED" in event["error"]
        assert event["kernel_exit_code"] == 0 and event["children_reaped"] and event["clean"]
        assert event["domains_live"] == 0 and event["domain_count"] == 3
        self.command("stop")
        _reaped([row["pid"], event["kernel_pid"]])
        assert self.current.resolve() == failed and self.good.resolve() == original
        self.reconcile()
        self.records.append({"failed": event, "current": failed.name, "last_good": original.name})
        assert self.select(python) == original
        self.exercise("python", rust)
        self.select(rust)
        self.exercise("rust", python)
        assert self.select(python) == original
        self.exercise("python", rust)


def _events(row: dict) -> list[dict]:
    return [
        json.loads(line)
        for line in Path(row["log"]).read_bytes().splitlines()
        if line.startswith(b'{"event"')
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("ghrah", "python", "rust", "work"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("验收需要启用断言")
    audit_kernel_pair(args.python.resolve(), args.rust.resolve())
    work = args.work.resolve()
    work.mkdir()
    check = Switch(args.ghrah.resolve(), work)
    try:
        check.verify(
            args.python.resolve() / "releases" / NAME,
            args.rust.resolve() / "releases" / NAME,
            _denied(args.rust.resolve(), work),
        )
    finally:
        if check.current.exists():
            check.command("stop")
        (work / "switch.json").write_text(
            json.dumps(check.records, indent=2, ensure_ascii=False) + "\n"
        )
