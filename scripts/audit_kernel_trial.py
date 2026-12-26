# SPDX-License-Identifier: Apache-2.0
"""从已核验的双端批次、真实进程与业务回执重建逐版试用证据。"""

import argparse
import hashlib
import json
from pathlib import Path

import ghrah_toolchain
from ghrah_toolchain.kernel_recovery import check_pair
from mei.package_runtime import NATIVE_SHA256
from package_audit import audit_kernel_pair


def _read(path):
    return json.loads(path.read_bytes())


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require(condition, item):
    if not condition:
        raise ValueError(f"未通过核对：{item}")


def _generation(tree):
    identity = hashlib.sha256(
        (_sha(tree / "runtime-plan.json") + _sha(tree / "runtime-requirements.txt")).encode()
    )
    return "plan-" + identity.hexdigest()[:20]


def _consumers(batch, root, source):
    shared = None
    for mode in ("python", "python-threaded", "rust"):
        side = mode.split("-")[0]
        tree = (
            batch
            / side
            / ("releases/core-minimal" if source == "direct" else "instances/core-minimal/current")
        )
        row = _read(root / source / f"{mode}.json")
        _require(row["backend"] == side and row["generation"] == _generation(tree), mode)
        _require(row["plan_sha256"] == _sha(tree / "runtime-plan.json"), "互调安装代")
        _require(row["kernel_ipc_override"] == ("threaded" if "-" in mode else None), mode)
        if side == "rust":
            _require(row["sha256"] == NATIVE_SHA256, "互调进程映像")
        _require(row["reaped"] and row["kernel_exit_code"] == row["service_count"] == 0, mode)
        _require(row["events"] == ["ready", "stopped"], "互调生命周期")
        calls = row["calls"]
        for route, caller in (
            ("python-to-go", "python"),
            ("go-to-node", "go-client"),
            ("python-to-node", "python-client"),
            ("node-to-python", "node"),
        ):
            _require(
                calls[route]
                == {
                    "service": route.split("-to-")[1],
                    "id": route,
                    "data": "AAH/QA==",
                    "principal": json.dumps(["ghrah", caller], separators=(",", ":")),
                },
                route,
            )
        for role in ("node", "go"):
            item = row[role]
            _require(item["unmounted"] == "PROVIDER_UNAVAILABLE", role)
            _require(item["old_handle"] == item["old_result"] == "STALE_REFERENCE", role)
            _require(len(set(item["restart_instances"])) == 2, role)
        go = row["go"]
        _require(go["unmounted_after_crash"] == "PROVIDER_UNAVAILABLE", "异常退出后的挂载")
        _require(
            all(
                go[k] == "ACCESS_DENIED"
                for k in ("denied_action", "denied_subject", "denied_invoke")
            ),
            "拒权",
        )
        _require(go["client_fd_count"]["before"] == go["client_fd_count"]["after"], "描述符回收")
        _require(
            go["wait_timeout_and_out_of_order"]
            == {
                "wait_timeout": "WAIT_TIMEOUT",
                "reply_order": ["fast", "slow"],
            },
            "超时续等及乱序",
        )
        _require(row["cancel"] == "CANCELLED" and row["crash"] == "STALE_REFERENCE", "在途结算")
        _require(
            row["mismatch"]
            == ("CONTRACT_MISMATCH" if side == "rust" else "方案包与提供者声明不一致"),
            "声明不符",
        )
        current = {
            k: row[k]
            for k in ("calls", "go_sha256", "go_checks_sha256", "node_sdk", "node_modules")
        }
        shared = shared or current
        _require(current == shared, "跨语言输入与回执")
    return shared


def _release(batch, root, name, side):
    release = batch / side / "releases" / name
    plan = _read(release / "runtime-plan.json")
    digest = _sha(release / "runtime-plan.json")
    generation = _generation(release)
    folder = root / "release" / side / name
    installed = _read(folder / "install.log")["data"]
    _require(
        installed["state"] == "installed"
        and installed["generation"] == generation
        and not installed["started"],
        "安装代",
    )
    started = _read(folder / "ready.json")
    _require(started["generation"] == generation and started["state"] == "running", generation)
    init = started["init"]
    _require(init["live"] and sorted(init["services"]) == sorted(plan["boot"]), name)
    _require(all(service["phase"] == "ready" for service in init["services"].values()), "服务就绪")
    events = [
        json.loads(line)
        for line in (folder / "instance.log").read_bytes().splitlines()
        if line.startswith(b'{"event"')
    ]
    _require([e["event"] for e in events] == ["ready", "stopped"], "生命周期")
    end = events[-1]
    _require(events[0]["kernel_pid"] == init["kernel_pid"] == end["kernel_pid"], name)
    _require(end["kernel_exit_code"] == end["service_count"] == 0, "关停")
    if side == "rust":
        _require(init["kernel"]["sha256"] == end["kernel"]["sha256"] == NATIVE_SHA256, name)
        _require(
            init["handshake"]
            == {
                "management": True,
                "namespace_root": False,
                "snapshot_pages": True,
                "exit_ack": True,
                "snapshot_revision": 0,
                "domain_count": 0,
            },
            "管理握手",
        )
        _require(end["children_reaped"] and end["clean"] and end["domains_live"] == 0, "进程回收")
    cleanup = _read(folder / "cleanup.json")
    _require(
        cleanup["exit_code"] == 0
        and cleanup["temp_removed"]
        and not cleanup["error"]
        and not cleanup["cleanup_error"],
        "临时安装域",
    )
    nodes = []
    if "observer" in plan["boot"]:
        probe = _read(folder / "probe.log")
        _require(probe["distro"] == name and probe["observer_nodes"], "浏览器")
        nodes = sorted(probe["observer_nodes"])
    return plan, {
        "generation": generation,
        "plan_sha256": digest,
        "nodes": nodes,
        "version": plan["version"],
        "members": plan["assembly"]["lock"]["members"],
    }


def _business(root, name, generations, nodes):
    if name == "kernel-only":
        _require(not nodes, "空图")
        return
    if name == "core-minimal":
        events = _read(root / "minimal/switch.json")
        runs = [e for e in events if "backend" in e]
        _require([r["generation"] for r in runs] == [generations[0], *generations], name)
        _require(
            [r["backend"] for r in runs] == ["python", "python", "rust", "python"]
            and all(r["reaped"] and r["live_update_rejected"] for r in runs),
            "最小版进程",
        )
        for field in ("agent_id", "branch_id", "database_inode"):
            _require(len({r[field] for r in runs}) == 1, field)
        _require(len({r["agent_instance_id"] for r in runs}) == 4, "进程换代")
        _require(
            any(
                e.get("failed", {}).get("clean")
                and "ACCESS_DENIED" in e["failed"]["error"]
                and e["current"] != e["last_good"]
                for e in events
            ),
            "部分服务拒权",
        )
        _require(
            any("reopened" in e and e["reopened"] != e["duplicate"] for e in events), "最小版监督"
        )
        return
    folder = root / "browser" / name
    row = _read(folder / "switch.json")
    runs = row["launches"]
    _require(
        row["profile"] == name and [Path(r["generation"]).name for r in runs] == generations, name
    )
    _require(len({r["dataInode"] for r in runs}) == 1 and all(r["reaped"] for r in runs), name)
    _require([r["backend"] for r in runs] == ["python", "rust", "python"], "浏览器后端")
    observer = runs[1]["observer"]
    _require(
        observer["old"] != observer["new"]
        and observer["otherServicesStable"]
        and observer["nodes"] == nodes,
        "Observer 重连",
    )
    if name == "agent-room":
        _require(row["requests"] == [["首轮"], ["首轮", "已收到首轮", "次轮"]], "模型上下文")
        _require(
            len(row["turns"]) == 2
            and len({t["message_id"] for t in row["turns"]}) == 2
            and row["conflict"] == 409
            and row["duplicate"] == row["turns"][1]["message_id"],
            "聊天去重",
        )
    elif name == "subject-project":
        _require(
            row["project_id"]
            and len(row["rooms"]) == 1
            and row["workspace"]
            and row["protected"] == 403,
            "项目和工作区",
        )
    else:
        _require(row["requests"] == ["approved", "cancelled", "denied"], "审批请求")
        _require(
            [t["state"] for t in row["turns"]] == ["completed", "interrupted", "completed"], "轮次"
        )
        _require(
            [e["id"] for e in row["effects"]] == ["approved", "denied"]
            and row["effects"][0]["result"]["bytes_written"] == len("批准后的正文\n".encode())
            and row["effects"][1]["result"]["error"] == "APPROVAL_DENIED",
            "业务效果",
        )
        _require(
            sorted(p.name for p in (folder / "workspace").iterdir()) == ["approved.txt"]
            and (folder / "workspace/approved.txt").read_text() == "批准后的正文\n",
            "文件回读",
        )


def _profile(batch, root, name, registered):
    py, previous = _release(batch, root, name, "python")
    rs, target = _release(batch, root, name, "rust")
    _require(previous["nodes"] == target["nodes"], "两端界面登记")
    _require(sorted(registered) == sorted(py["boot"]) == sorted(rs["boot"]), "服务登记")
    pair = check_pair(py, rs)
    rows = _read(root / "recovery" / f"{name}.json")
    runs = [r for r in rows if "backend" in r]
    generations = [previous["generation"], target["generation"], previous["generation"]]
    _require([r["generation"] for r in runs[-3:]] == generations, "实际往返")
    _require([r["backend"] for r in runs[-3:]] == ["python", "rust", "python"], "实际后端")
    _require(all(r["exclusive"] and r["kernel_pid"] in r["reaped"] for r in runs), "唯一写入者")
    reviews = [r for r in rows if "readers" in r][-2:]
    _require(
        [r["readers"] for r in reviews] == [pair["readers"], pair["readers"][::-1]], "兼容组合"
    )
    _require(
        [(r["from"], r["to"]) for r in reviews]
        == list(zip(generations[:-1], generations[1:], strict=True)),
        "换代方向",
    )
    _require(reviews[0]["data_identity"] == reviews[1]["data_identity"], "数据根身份")
    _business(root, name, generations, target["nodes"])
    return {
        "python": previous,
        "rust": target,
        "registered": registered,
        "readers": pair["readers"],
    }


def audit(batch: Path, root: Path) -> dict:
    """逐版核验。任一项不符时不签发该轮完整结果。"""
    paired = audit_kernel_pair(batch / "python", batch / "rust")
    consumers = _consumers(batch, root, "consumers")
    _require(consumers == _consumers(batch, root, "direct"), "初装与复装互调结果")
    return {
        "toolchain": ghrah_toolchain.__version__,
        "consumers": consumers,
        "distributions": {
            key: _profile(batch, root, key, value["registered"]) for key, value in paired.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("必须启用断言")
    print(
        json.dumps(
            audit(args.batch.resolve(), args.evidence.resolve()), ensure_ascii=False, indent=2
        )
    )
