# SPDX-License-Identifier: Apache-2.0
"""在专用空目录中用两代已安装程序顺序打开同一实例，核对登记、旧请求与回退。"""

import argparse
import hashlib
import json
import os
import selectors
import sqlite3
import subprocess
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


def _env(work: Path) -> dict:
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith(("GHRAH_", "AGENTCONF_"))},
        "HOME": str(work),
        "XDG_CONFIG_HOME": str(work),
        "GHRAH_HOME": str(work),
        "GHRAH_SUBJECT_DB_PATH": "data/subject-project/project.sqlite3",
        "GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE": "projects/{project_id}",
        "GHRAH_SUBJECT_WORKSPACE_ROOT": "workspace",
        "GHRAH_SUBJECT_ABILITY_INSTALL_ROOT": "data/abilities",
        "GHRAH_SUBJECT_AGENTCONF_DB_PATH": ".agentconf/config.db",
        "GHRAH_SUBJECT_LOG_LEVEL": "warning",
    }


def _python(generation: Path) -> Path:
    return generation / "env/.venv/bin/python"


@contextmanager
def _running(generation: Path, work: Path, env: dict) -> Iterator[str]:
    args = [
        _python(generation),
        "-I",
        "-B",
        "-m",
        "ghrah_service_manager",
        "--runtime-plan",
        generation / "runtime-plan.json",
        "--instance-root",
        work,
        "--data-root",
        work / "data",
    ]
    with subprocess.Popen(args, cwd=work, env=env, stdout=subprocess.PIPE) as proc:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                if not selector.select(90):
                    raise TimeoutError("等待安装代启动超时")
            ready = json.loads(proc.stdout.readline())
            assert ready["event"] == "ready", ready
            url = ready["services"]["observer"]["details"]["observer_url"]
            assert url.startswith("http://127.0.0.1:")
            yield url
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                tail, _ = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        stopped = json.loads(tail.splitlines()[-1])
        assert proc.returncode == 0 and stopped["event"] == "stopped"
        assert stopped["service_count"] == stopped["kernel_exit_code"] == 0


def _probe(url: str, work: Path) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(path: str, args: dict | None = None) -> dict:
        data = json.dumps(args).encode() if args is not None else None
        request = urllib.request.Request(url + path, data, {"Content-Type": "application/json"})
        try:
            with opener.open(request, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise AssertionError((path, error.code, error.read()[:400])) from error

    def project(action: str, **args) -> dict:
        return call("/api/subject/project/" + action, args)

    nodes = sorted(n["component"] for n in call("/observer/directory?schema=1")["nodes"])
    assert nodes.count("subject") == 1 and "subject-agent-templates" in nodes
    report = call("/api/subject/instance-storage")
    paths = {item["label"]: item["path"] for item in report["paths"]}
    base = work / "data/subject-project"
    assert paths["Subject 数据库"] == str(base / "project.sqlite3")
    assert paths["Project 持久化根"] == str(work / "projects")
    assert paths["托管 Workspace 根"] == str(work / "workspace")
    assert paths["Agent 运行意图库"] == str(work / "data/init/project-agent-desired.sqlite3")
    assert str(work / "data/init") in {item["path"] for item in report["workspace"]["protected"]}
    endpoints = call("/api/subject/agent-templates/endpoints", {"cursor": None})
    assert "sample-model" in endpoints["items"], endpoints
    created = project("project-create", request_id="project", name="匿名项目", description="旧实例")
    key = created["project_id"]
    room = project("room-create", request_id="room", project_id=key, name="讨论室")
    workspace = project(
        "workspace-attach",
        request_id="mount",
        project_id=key,
        path=str(work / "workspace"),
        name="工作区",
        expected_revision=0,
    )
    template = call(
        "/api/subject/agent-templates/create",
        {
            "request_id": "template",
            "config": {
                "metadata": {"namespace": "sample", "name": "writer"},
                "model": {"endpoint_name": "sample-model"},
                "prompt": {"system_prompt": "本地样本"},
                "available_members": [
                    {
                        "namespace": "ghrah",
                        "name": "core",
                        "member": "ghrah.core.conversation",
                        "type": "operation",
                        "version": "0.1.0",
                        "ability_type": "external",
                    }
                ],
            },
        },
    )
    agent = project(
        "project-agent-create",
        request_id="agent",
        project_id=key,
        name="匿名助手",
        template_id=template["template_id"],
        template_revision=1,
        abilities=[
            {
                "package": "ghrah.core",
                "version": "0.1.0",
                "member": "conversation",
                "kind": "operation",
            }
        ],
    )
    return {
        "nodes": nodes,
        "project": created,
        "room": room,
        "workspace": workspace,
        "template": template,
        "agent": agent,
        "current": [
            project("project-get", project_id=key),
            project("room-get", project_id=key, room_id=room["room_id"]),
            project("workspace-list", project_id=key),
            call("/api/subject/agent-templates/get", {"template_id": template["template_id"]}),
        ],
    }


def _facts(work: Path, key: str) -> dict:
    rows = {}
    for path, tables in [
        (
            work / "data/subject-project/project.sqlite3",
            ("projects", "rooms", "agent_templates", "project_agents", "requests"),
        ),
        (work / "projects" / key / ".ghrah-workspaces.sqlite3", ("mounts", "requests")),
    ]:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            for table in tables:
                records = sorted(map(repr, db.execute(f"SELECT * FROM {table}")))
                assert records and (table == "requests" or len(records) == 1), table
                rows[path.name + "/" + table] = {
                    "count": len(records),
                    "sha256": hashlib.sha256(json.dumps(records).encode()).hexdigest(),
                }
    return rows


def main() -> None:
    """在旧版创建匿名实例，用新旧版重放请求，只输出对象标识和摘要。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--custom-agentconf", action="store_true", help="核对非默认模型库投影")
    args = parser.parse_args()
    if not __debug__:
        parser.error("验收需要启用断言")
    old = args.previous.resolve(strict=True)
    new = args.candidate.resolve(strict=True)
    assert old != new
    revisions = []
    for generation in (old, new):
        plan = json.loads((generation / "runtime-plan.json").read_bytes())
        assert plan["id"] == "ghrah"
        revisions.append(
            {row["id"]: row["revision"] for row in plan["assembly"]["lock"]["members"]}
        )
    before, after = revisions
    assert before["ghrah-subject"] == 4 and before["ghrah-service-manager"] == 5
    assert after["ghrah-subject"] >= 5 and after["ghrah-service-manager"] >= 6
    assert after["ghrah-observer"] >= 5 and after["ghrah-observer-backend"] >= 7
    work = args.out.resolve()
    work.mkdir(parents=True)
    (work / "workspace").mkdir()
    env = _env(work)
    if args.custom_agentconf:
        env["GHRAH_SUBJECT_AGENTCONF_DB_PATH"] = "data/agentconf/config.db"
    model_db = work / env["GHRAH_SUBJECT_AGENTCONF_DB_PATH"]
    model_db.parent.mkdir(parents=True)
    subprocess.run(
        [
            _python(old),
            "-I",
            "-B",
            "-c",
            """
import sys
from pathlib import Path
from agentconf import AgentsConfig
with AgentsConfig(Path(sys.argv[1])) as cfg:
    cfg.create_provider("sample", "openai", "http://127.0.0.1:1/v1")
    cfg.create_model_endpoint("sample", "sample-model", "local", "openai.chat_completions")
""",
            model_db,
        ],
        cwd=work,
        env=env,
        check=True,
    )
    baseline = facts = None
    results = []
    for stage, generation in [("previous", old), ("candidate", new), ("rollback", old)]:
        with _running(generation, work, env) as url:
            result = _probe(url, work)
        key = result["project"]["project_id"]
        current = _facts(work, key)
        if baseline is None:
            baseline, facts = result, current
        assert result == baseline, (stage, [k for k in baseline if result[k] != baseline[k]])
        assert current == facts, (stage, [k for k in current if current[k] != facts[k]])
        results.append(
            {
                "stage": stage,
                "project_id": key,
                "room_id": result["room"]["room_id"],
                "template_id": result["template"]["template_id"],
                "agent_id": result["agent"]["agent_id"],
                "nodes": result["nodes"],
                "model_path": env["GHRAH_SUBJECT_AGENTCONF_DB_PATH"],
                "tables": current,
            }
        )
        print(stage, "读写及停机通过", flush=True)
    (work / "observed.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
