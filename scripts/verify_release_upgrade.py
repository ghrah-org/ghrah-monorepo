# SPDX-License-Identifier: Apache-2.0
"""在隔离实例中验收两个正式发布目录的停机换代和回退。"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from release_smoke import REPLY, ModelHandler
from verify_release import write_json


class UpgradeCheck:
    """管理复用同一数据根的正式实例和逐阶段证据。"""

    def __init__(self, ghrah: Path, root: Path, evidence: Path, model_url: str) -> None:
        self.evidence = evidence
        self.root = root
        self.instance = root / "install" / "upgrade"
        self.data = self.instance / "data"
        self.ghrah = [str(ghrah), "distro"]
        self.env = {
            **os.environ,
            "GHRAH_HOME": str(self.instance.parent),
            "HOME": str(root / "user"),
            "TMPDIR": str(root / "tmp"),
            "GHRAH_RELEASE_MODEL_URL": model_url,
        }
        (root / "user").mkdir()
        (root / "tmp").mkdir()
        self.records: dict = {}

    def cli(self, *args: str, document: bool = False, error: str | None = None) -> dict:
        """执行一次正式 CLI 命令并把输出留在证据目录。"""
        command = [*self.ghrah, *args, *(("--json",) if document else ())]
        result = subprocess.run(command, env=self.env, text=True, capture_output=True, timeout=240)
        with (self.evidence / "cli.log").open("a", encoding="utf-8") as stream:
            stream.write(f"{args!r} -> {result.returncode}\n{result.stdout}{result.stderr}\n")
        if error:
            assert result.returncode and error in result.stdout + result.stderr, result
            return {}
        assert result.returncode == 0, result
        return json.loads(result.stdout)["data"] if document else {}

    def state(self) -> dict:
        """读取实例当前状态。"""
        return self.cli("status", "upgrade", document=True)

    def selected(self) -> tuple[str, str]:
        """读取当前代和最后成功代。"""
        return (
            (self.instance / "current").resolve().name,
            (self.instance / "last-good").resolve().name,
        )

    def start(
        self, generation: str, label: str, *, fail: bool = False, initial: bool = False
    ) -> dict:
        """等候首个就绪或启动失败，并读取原始 Init 回执。"""
        launch = self.cli("start", "upgrade", document=True)
        log = Path(launch["log"])
        expected = "failed" if fail else "running"
        for _ in range(600):
            state = self.state()
            if state["state"] == expected and (fail or state.get("init", {}).get("live")):
                break
            assert state["state"] not in {"running", "failed"} or not fail, state
            assert state["state"] != "failed", state
            time.sleep(0.1)
        else:
            raise TimeoutError(f"{label} 未达到 {expected}")
        assert launch["generation"] == generation, launch
        receipts = read_events(log)
        self.records[label] = {
            "generation": generation,
            "state": state["state"],
            "events": receipts,
        }
        if fail:
            assert not any(item["event"] == "ready" for item in receipts), receipts
            assert receipts[-1]["event"] == "failed" and receipts[-1]["phase"] == "startup", (
                receipts
            )
            assert receipts[-1]["kernel_exit_code"] == 0, receipts
            assert not list((self.root / "tmp").rglob("*.sock")), receipts
            self.records[label]["toolchain_error"] = state.get("error")
        else:
            assert receipts[-1]["event"] == "ready", receipts
            assert receipts[-1]["service_count"] == (13 if initial else 12), receipts
        return state

    def stop(self, started: dict, label: str) -> None:
        """核对停机事件、内核退出、全部进程及控制套接字。"""
        self.cli("stop", "upgrade")
        assert self.state()["state"] == "stopped"
        receipt = read_events(Path(started["log"]))[-1]
        assert (
            receipt["event"] == "stopped"
            and receipt["kernel_exit_code"] == receipt["service_count"] == 0
        )
        init = started["init"]
        assert not Path(init["control_socket"]).exists()
        for pid in [init["kernel_pid"], *(row.get("pid") for row in init["services"].values())]:
            if pid:
                stat = Path(f"/proc/{pid}/stat")
                assert not stat.exists() or stat.read_text().rsplit(") ", 1)[-1].startswith("Z "), (
                    pid
                )
        self.records[label]["stopped"] = receipt

    def override(self) -> list[tuple]:
        """用只读连接直接查询实例级 SQLite 开机覆盖。"""
        database = self.data / "init" / "service-policy.sqlite3"
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            rows = connection.execute(
                "SELECT service, component, definition, enabled FROM boot_policy"
            ).fetchall()
        assert rows == [("room-composer", "ghrah-subject", "room-composer", 0)], rows
        return rows

    def verify_data(self, started: dict, project: str, marker: Path, label: str) -> None:
        """从运行中的安装代回读项目、Room 和 Workspace 记录。"""
        address = started["addresses"]["observer"]
        routes = "/api/subject/project/"
        items = request(address, routes + "project-list", {})["items"]
        assert any(item["project_id"] == project for item in items), items
        mounts = request(address, routes + "workspace-list", {"project_id": project})
        assert str(marker.parent) in json.dumps(mounts, ensure_ascii=False), mounts
        assert marker.read_text() == "workspace retained\n"
        messages = json.dumps(request(address, "/api/room/chat"), ensure_ascii=False)
        assert messages.count(REPLY) == 1 and "正式代换代样本" in messages, messages
        services = self.cli("upgrade", "service", "status", document=True)["result"]
        assert services["room-composer"]["enabled"] is False
        assert services["room-composer"]["phase"] == "stopped"
        self.records[label]["business"] = {
            "project": project,
            "room_replies": 1,
            "workspace": "retained",
        }
        self.records[label]["boot_policy"] = self.override()

    def update(self, release: Path) -> str:
        """更新停止实例并返回实际选择的安装代。"""
        return self.cli("update", "upgrade", "--release", str(release), document=True)["generation"]

    def use(self, release: Path, generation: str, project: str, marker: Path, label: str) -> None:
        """显式选择并启动指定代，随后验证业务数据并正常停机。"""
        assert self.update(release) == generation
        started = self.start(generation, label)
        self.verify_data(started, project, marker, label)
        self.stop(started, label)
        assert self.selected() == (generation, generation)

    def run(self, a: Path, b: Path) -> None:
        """运行干净首装、成功升级及三类故障场景。"""
        assert not self.data.exists()
        a_id = self.cli("install", "upgrade", "--release", str(a), document=True)["generation"]
        interpreter = self.instance / "current" / "env" / ".venv" / "bin" / "python"
        subprocess.run(
            [str(interpreter), "-I", str(Path(__file__).with_name("release_smoke.py"))],
            env=self.env,
            check=True,
        )
        first = self.start(a_id, "clean_install", initial=True)
        address = first["addresses"]["observer"]
        routes = "/api/subject/project/"
        assert request(address, routes + "project-list", {})["items"] == []
        assert REPLY not in json.dumps(request(address, "/api/room/chat"), ensure_ascii=False)
        project = request(
            address, routes + "project-create", {"name": "正式代验收", "request_id": "upgrade"}
        )["project_id"]
        workspace = self.root / "workspace"
        workspace.mkdir()
        marker = workspace / "probe.txt"
        marker.write_text("workspace retained\n")
        mount = {"project_id": project, "name": "验收 Workspace", "expected_revision": 0}
        request(
            address,
            routes + "workspace-attach",
            {**mount, "path": str(self.data / "init"), "request_id": "denied"},
            403,
        )
        request(
            address,
            routes + "workspace-attach",
            {**mount, "path": str(workspace), "request_id": "mount"},
        )
        request(
            address,
            "/api/room/chat",
            {"text": "正式代换代样本", "client_request_id": "upgrade-turn"},
        )
        for _ in range(160):
            if REPLY in json.dumps(request(address, "/api/room/chat"), ensure_ascii=False):
                break
            time.sleep(0.15)
        else:
            raise TimeoutError("未收到用于换代验证的 Room 回复")
        self.cli("upgrade", "service", "disable", "room-composer")
        self.override()
        self.stop(first, "clean_install")

        check = self.cli("update", "upgrade", "--release", str(b), "--check", document=True)
        b_id = check["candidate"]
        assert check["current"] == a_id and b_id != a_id
        self.use(b, b_id, project, marker, "upgrade")
        self.use(a, a_id, project, marker, "restore_baseline")

        corrupt, _ = self.variant(b, "corrupt")
        (corrupt / "components" / "ghrah-kernel" / "manifest.json").write_text("{}")
        self.cli("update", "upgrade", "--release", str(corrupt), error="摘要")
        assert self.selected() == (a_id, a_id)
        again = self.start(a_id, "preflight_rejected")
        self.verify_data(again, project, marker, "preflight_rejected")
        self.stop(again, "preflight_rejected")

        blocked, plan = self.variant(b, "port-blocked")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            plan["services"]["observer"]["settings"]["port"] = listener.getsockname()[1]
            write_json(blocked / "runtime-plan.json", plan)
            blocked_id = self.update(blocked)
            assert blocked_id not in {a_id, b_id} and self.selected() == (blocked_id, a_id)
            self.start(blocked_id, "before_ready_failure", fail=True)
        assert self.selected() == (a_id, a_id)
        resumed = self.start(a_id, "automatic_rollback")
        self.verify_data(resumed, project, marker, "automatic_rollback")
        self.stop(resumed, "automatic_rollback")

        business, plan = self.variant(b, "business-failure")
        descriptor = plan["observer_publications"]["subject"]["descriptor"]
        descriptor["routes"] = [
            item for item in descriptor["routes"] if item["action"] != "project_list"
        ]
        write_json(business / "runtime-plan.json", plan)
        business_id = self.update(business)
        assert business_id not in {a_id, b_id}
        failed = self.start(business_id, "after_ready_failure")
        assert self.selected() == (business_id, business_id)
        request(failed["addresses"]["observer"], routes + "project-list", {}, 404)
        self.records["after_ready_failure"]["business_http_status"] = 404
        self.override()
        self.stop(failed, "after_ready_failure")
        self.use(a, a_id, project, marker, "explicit_rollback")

    def variant(self, release: Path, name: str) -> tuple[Path, dict]:
        """从 B 派生故障用副本，并给它独立的安装代身份。"""
        target = self.root / name
        shutil.copytree(release, target, symlinks=True)
        plan_path = target / "runtime-plan.json"
        plan = json.loads(plan_path.read_text())
        plan["version"] += f".{name}"
        write_json(plan_path, plan)
        return target, plan


def read_events(path: Path) -> list[dict]:
    """从实例日志提取机器可读的 Init 生命周期行。"""
    return [
        event
        for line in path.read_text().splitlines()
        if line.startswith("{") and "event" in (event := json.loads(line))
    ]


def request(address: str, path: str, body: dict | None = None, expected: int | None = None) -> dict:
    """调用本地 Observer API，必要时确认预期失败状态码。"""
    payload = None if body is None else json.dumps(body).encode()
    req = Request(address + path, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=8) as response:
            assert expected is None, response.status
            return json.load(response)
    except HTTPError as exc:
        if exc.code != expected:
            raise RuntimeError(f"{path} 返回 {exc.code}: {exc.read().decode()}") from exc
        return {}


def main() -> None:
    """以独立临时根验证候选并保留所有判据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ghrah", "a", "b", "evidence", "temp-parent"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gt2-", dir=args.temp_parent) as temp:
        with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as model:
            model_thread = Thread(target=model.serve_forever, daemon=True)
            model_thread.start()
            test = UpgradeCheck(
                args.ghrah, Path(temp), args.evidence, f"http://127.0.0.1:{model.server_port}/v1"
            )
            try:
                test.run(args.a, args.b)
            finally:
                write_json(args.evidence / "upgrade.json", test.records)
                try:
                    if test.instance.exists() and test.state()["state"] in {"starting", "running"}:
                        test.cli("stop", "upgrade")
                finally:
                    model.shutdown()
                    model_thread.join()


if __name__ == "__main__":
    main()
