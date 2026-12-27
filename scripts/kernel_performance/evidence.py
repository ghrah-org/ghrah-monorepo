# SPDX-License-Identifier: Apache-2.0
"""从安装代身份、逐条计时记录和进程树采样重建一轮验收。"""

import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

from traffic import RECORD

NS = 1_000_000_000


def read(path: Path) -> dict:
    """读取一份 JSON 证据。"""
    return json.loads(path.read_bytes())


def digest(path: Path) -> str:
    """计算指定输入的完整摘要。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check(ok, item):
    if not ok:
        raise ValueError("证据不符 " + str(item))


def _q(sorted_values, p):
    return sorted_values[math.ceil(len(sorted_values) * p) - 1] / 1000 if sorted_values else None


def _stats(block, errors):
    samples = sorted(duration for _, _, duration, code in block if not code)
    missing = Counter(errors[code] for _, _, _, code in block if code)
    return dict(
        count=len(block),
        ok=len(samples),
        errors=dict(missing),
        p50=_q(samples, 0.5),
        p99=_q(samples, 0.99),
        p999=_q(samples, 0.999),
        max_ms=_q(samples, 1),
        late99_ms=_q(sorted(r[1] for r in block), 0.99),
    )


def timing(folder: Path, steps: list, *, control: bool = False) -> dict:
    """按到达序号还原耗时。失败保留在分母，突发清空时间包含跨段完成的请求。"""
    prefix = "control" if control else "load"
    meta = read(folder / (prefix + ".json"))
    rate = "control" if control else "rate"
    count = sum(s[rate] * s["seconds"] for s in steps)
    raw = (folder / (prefix + ".bin")).read_bytes()
    _check(meta["total"] == count and len(raw) == count * RECORD.size, prefix + " 记录长度")
    rows = [None] * count
    errors = {v: k for k, v in meta["errors"].items()}
    failed = Counter()
    for entry in RECORD.iter_unpack(raw):
        i, late, elapsed, code = entry
        _check(i < count and rows[i] is None and late <= elapsed, prefix + " 序号或耗时")
        rows[i] = entry
        if code:
            failed[errors[code]] += 1
    _check(failed == meta["failures"], prefix + " 失败分布")
    pos = 0
    result = {}
    for step in steps:
        label = step["label"]
        n = step[rate]
        end = pos + n * step["seconds"]
        block = rows[pos:end]
        value = _stats(block, errors)
        value["per_second"] = [_stats(block[b : b + n], errors) for b in range(0, len(block), n)]
        value["rate"] = n
        value["drain_ms"] = max(
            0,
            max(
                (j / n - step["seconds"]) * 1000 + elapsed / 1000
                for j, (_, _, elapsed, _) in enumerate(block)
            ),
        )
        result[label] = value
        pos = end
    return dict(
        total=count,
        ok=count - sum(failed.values()),
        errors=dict(failed),
        peak_pending=meta["peak_pending"],
        p99=_q(sorted(r[2] for r in rows if not r[3]), 0.99),
        phases=result,
    )


def _resources(folder, plan, events):
    rows = [json.loads(line) for line in (folder / "samples.jsonl").read_bytes().splitlines()]
    kernel = plan["identity"]["pid"]
    roles = {v["pid"]: k for k, v in events[0].get("services", {}).items()}
    roles.update({rows[0][2][0][0]: "manager", kernel: "kernel"})
    ids = {p[0]: p[-1] for p in rows[0][2]}
    _check(set(roles) == set(ids) == set(read(folder / "reaped")), "整组进程")
    stamps = []
    scans = []
    for stamp, cost, ps in rows:
        _check({p[0]: p[-1] for p in ps} == ids and len(ps) == len(ids), "样本进程变更")
        _check(not stamps or stamp > stamps[-1], "采样时序")
        by_role = {roles[r[0]]: r[1:5] for r in ps}
        by_role["group"] = [sum(r[i] for r in ps) for i in range(1, 5)]
        stamps.append(stamp)
        scans.append(by_role)
    steps = plan["steps"]
    base = next(s for s in steps if s["label"] == "base")
    start = steps[0]["start"]
    end = steps[-1]["start"] + steps[-1]["seconds"] * NS
    left = base["start"]
    right = left + base["seconds"] * NS

    def between(a, b):
        return [s for t, s in zip(stamps, scans, strict=True) if a <= t < b]

    active = between(start, end)
    warm = between(0, start)
    rest = between(end + NS, end + 3 * NS)
    steady = between(left, right)
    _check(warm and rest and steady and active, "缺少采样窗口")
    first = min(range(len(stamps)), key=lambda i: abs(stamps[i] - left))
    last = min(range(len(stamps)), key=lambda i: abs(stamps[i] - right))
    dt = (stamps[last] - stamps[first]) / NS
    span = min(base["seconds"] // 2, 60) * NS
    initial = between(left, left + span)
    final = between(right - span, right)
    metrics = {}
    for role in scans[0]:

        def med(section, key=0, role=role):
            return median(row[role][key] for row in section)

        ticks = scans[last][role][1] - scans[first][role][1]
        metrics[role] = dict(
            pss=med(steady) / 1024,
            peak=max(r[role][0] for r in active) / 1024,
            drift=(med(final) - med(initial)) / 1024,
            cpu_pct=100 * ticks / dt / plan["clock_ticks"],
            fd_before=med(warm, 2),
            fd_after=med(rest, 2),
            fd_delta=med(rest, 2) - med(warm, 2),
            fd_peak=max(r[role][2] for r in active),
            threads=max(r[role][3] for r in active),
        )
    return dict(
        roles=metrics,
        count=len(rows),
        max_scan_ms=max(r[1] for r in rows) / 1e6,
        gap_ms=max(b - a for a, b in zip(stamps, stamps[1:])) / 1e6,
    )


def inspect_run(folder: Path, config: dict, sha: str, stage: str, case: str, side: str) -> dict:
    """核对计划、进程身份、逐条请求和清理回执，原样保留所有失败。"""
    plan = read(folder / "plan.json")
    row = plan["identity"]
    target = config["cases"][case]
    name = target["profile"]
    _check(row["backend"] == side and row["profile"] == name and plan["case"] == case, "发行版")
    _check(
        plan["config"] == sha
        and plan["plan"] == config["plans"][name][side]
        and row["generation"] == config["generations"][name][side],
        "安装代",
    )
    _check(sorted(map(int, target["cpu"].split(","))) == row["affinity"], "CPU 绑定")
    if target.get("variant"):
        _check(
            (folder / "opened").read_text() == "nonblocking" and (folder / "done").is_file(),
            "调用端点",
        )
    events = read(folder / "events.json")
    _check([e["event"] for e in events] == ["ready", "stopped"], "管理器生命周期")
    begin, end = events
    _check(
        begin["service_count"] == len(begin.get("services", {}))
        and all(r["phase"] == "ready" for r in begin.get("services", {}).values()),
        "就绪服务",
    )
    _check((Path(row["exe"]).name == "ghrah-kernel-rs") == (side == "rust"), "运行程序")
    _check(
        begin["kernel_pid"] == row["pid"] == end["kernel_pid"]
        and end["kernel_exit_code"] == end["service_count"] == 0,
        "关停",
    )
    if side == "rust":
        _check(
            row["sha256"] == config["native"] == begin["kernel"]["sha256"]
            and end["clean"]
            and end["children_reaped"]
            and end["domains_live"] == 0,
            "原生回收",
        )
    _check(len(target[stage]) == len(plan["steps"]), "时序")
    due = plan["steps"][0]["start"]
    for step, (label, seconds, rate) in zip(plan["steps"], target[stage], strict=True):
        _check(
            step
            == dict(label=label, seconds=seconds, rate=rate, control=config["control"], start=due),
            "负载",
        )
        due += seconds * NS
    after = read(folder / "after.json")
    _check(not after["policy_requests"] and not plan["before"]["policy_requests"], "待处理请求")

    def domains(observation):
        return sorted((d["domain_id"], d["pid"], d["service_key"]) for d in observation["domains"])

    _check(
        domains(plan["before"]) == domains(after)
        and all(
            d["state"] == "ready"
            and not d["reaped"]
            and d["pid"] == begin["services"][d["service_key"]]["pid"]
            for d in after["domains"]
        )
        and len(after["domains"]) == begin["service_count"],
        "服务重启",
    )
    return dict(
        path=folder.name,
        identity=row,
        load=timing(folder, plan["steps"]),
        control=timing(folder, plan["steps"], control=True),
        resources=_resources(folder, plan, events),
        pending=sum(d.get("inflight", 0) for d in after["domains"]),
    )
