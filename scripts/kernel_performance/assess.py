# SPDX-License-Identifier: Apache-2.0
"""依据测前锁定的门槛逐项判定，缺少正式轮、未达最低档或遇到右删失时不推算极限。"""

import argparse
import json
from pathlib import Path
from statistics import median

from evidence import digest, inspect_run, read


def _pass(item, rule, case):
    return (
        item["ok"] >= rule["completion"] * item["count"]
        and item["p99"] is not None
        and item["p99"] <= case["p99_ms"]
    )


def _recovery(parts, rule):
    base = parts["base"]["p99"]
    if base is None:
        return None
    threshold = max(base * 2, base + 5)
    valid = 0
    for i, r in enumerate(parts["recover"]["per_second"]):
        if (
            r["ok"] == r["count"]
            and r["p99"] <= threshold
            and parts["burst"]["drain_ms"] <= i * 1000
        ):
            valid += 1
        else:
            valid = 0
        if valid == rule["recovery_consecutive"]:
            return i + 1
    return None


def metrics(data: dict, case: dict, rule: dict, *, soak: bool) -> dict:
    """按同一完成率与尾延迟上限取连续通过档，并独立记录稳定性和突发问题。"""
    phases = data["load"]["phases"]
    base = phases["base"]
    control = data["control"]
    memory = data["resources"]
    group = memory["roles"]["group"]
    kernel = memory["roles"]["kernel"]
    flags = []

    def need(cond, label):
        if not cond:
            flags.append(label)

    need(memory["gap_ms"] <= 1000 and base["late99_ms"] <= 5, "noise")
    need(_pass(base, rule, case), "base")
    need(base["p999"] is not None and base["p999"] <= case["p999_ms"], "p999")
    need(
        control["ok"] >= rule["control_completion"] * control["total"]
        and control["p99"] is not None
        and control["p99"] <= rule["control_p99_ms"],
        "control",
    )
    need(not data["pending"], "pending")
    need(
        kernel["fd_delta"] <= rule["fd_kernel_delta"]
        and group["fd_delta"] <= rule["fd_group_delta"],
        "fd",
    )
    if soak:
        need(
            kernel["drift"] <= rule["pss_drift_mib"][0]
            and group["drift"] <= rule["pss_drift_mib"][1],
            "drift",
        )
    recovered = _recovery(phases, rule)
    need(recovered and recovered <= rule["recovery_sec"], "recovery")
    burst = phases["burst"]
    need(not set(burst["errors"]).difference({"LIMIT", "BUSY", "QUOTA_EXCEEDED"}), "burst-errors")
    need(not set(data["load"]["errors"]).difference({"LIMIT", "BUSY", "QUOTA_EXCEEDED"}), "errors")
    steps = [base] + [r for k, r in phases.items() if k.startswith("rate")]
    level = None
    for step in steps:
        if not _pass(step, rule, case):
            break
        level = step["rate"]
    return dict(
        kernel_pss=kernel["pss"],
        group_peak=group["peak"],
        p99=base["p99"],
        capacity=level if not soak else None,
        top=not soak and level == steps[-1]["rate"],
        p999=base["p999"],
        ok=base["ok"],
        count=base["count"],
        control_p99=control["p99"],
        control_failed=control["total"] - control["ok"],
        recovered=recovered,
        flags=flags,
        burst_success=burst["ok"] / burst["count"],
        burst_failed=burst["count"] - burst["ok"],
        drain=burst["drain_ms"],
        cpu_ms_1k=group["cpu_pct"] * 10000 * base["count"] / base["ok"] / base["rate"]
        if base["ok"]
        else None,
        kernel_cpu=kernel["cpu_pct"],
        group_cpu=group["cpu_pct"],
        fd=[kernel["fd_delta"], group["fd_delta"]],
        drift=[kernel["drift"], group["drift"]],
    )


def _compare(pairs, key, floor, budget):
    values = [[x[side][key] for x in pairs] for side in ("python", "rust")]
    if any(v is None for seq in values for v in seq) or any(x <= 0 for seq in values for x in seq):
        return dict(status="missing", samples=values)
    py, rs = values
    gains = [
        round((b - a) * 100 / a * (1 if key == "capacity" else -1), 10)
        for a, b in zip(py, rs, strict=True)
    ]
    centers = list(map(median, values))
    noise = max(
        [floor]
        + [
            100 * median(abs(v - center) for v in seq) / center
            for seq, center in zip(values, centers, strict=True)
        ]
    )
    # 双端均通过最高档时只能确认下界，两个相同的下界不能证明提升。
    status = "unproven"
    if median(gains) < -budget:
        status = "regressed"
    elif min(gains) > 0 and median(gains) > round(noise, 10):
        status = "improved"
    return dict(
        status=status, medians=centers, noise=noise, paired_pct=gains, median_pct=median(gains)
    )


def compare(pairs: list, rule: dict) -> dict:
    """输出每个指标的三个配对差值、噪声下限与独立结论。"""
    if len(pairs) != 3:
        raise ValueError("需要三对正式样本")
    result = {}
    for key, floor, budget in zip(
        rule["primary"], rule["improvement_pct"], rule["regression_pct"], strict=True
    ):
        result[key] = _compare(pairs, key, floor, budget)
    return result


def _problems(pairs, rule):
    flags = set()
    cpu = []
    for pair in pairs:
        py, rs = pair["python"], pair["rust"]
        flags.update(rs["flags"])
        if "noise" in py["flags"]:
            flags.add("baseline-noise")
        if round(py["burst_success"] - rs["burst_success"], 10) > 0.05:
            flags.add("burst-gap")
        if py["cpu_ms_1k"] and rs["cpu_ms_1k"]:
            cpu.append(100 * (rs["cpu_ms_1k"] / py["cpu_ms_1k"] - 1))
        else:
            flags.add("cpu-missing")
    if cpu and median(cpu) > rule["cpu_regression_pct"]:
        flags.add("cpu")
    return sorted(flags)


def _rounds(folder, path, config, stage, key, out):
    case = config["cases"][key]
    selected = [k for k, v in config["cases"].items() if stage in v]
    position = selected.index(key)
    count = config["rounds"][stage]
    if count % 2 or count != (2 if stage == "soak" else 6):
        raise ValueError("轮次不完整")
    pairs = []
    for i in range(count):
        side = ("python", "rust")[(position + i + i // 2) % 2]
        source = folder / f"{stage}-{i}-{key}-{side}"
        evidence = inspect_run(source, config, digest(path), stage, key, side)
        value = metrics(evidence, case, config["criteria"], soak=stage == "soak")
        if i % 2 == 0:
            pairs.append({})
        pairs[-1][side] = value
        (out / (source.name + ".json")).write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2)
        )
    return pairs


def evaluate(config_file: Path, folder: Path, out: Path) -> dict:
    """全批重放，任一必测场景退化、未测或恢复不合格时拒绝切换。"""
    config = read(config_file)
    if (
        "supplement" in config
        or set(config["cases"]) != set(config["plans"]) | {"fanout", "inflight", "mixed"}
        or len(config["plans"]) != 6
    ):
        raise ValueError("需要完整的六版和三组专项输入")
    out.mkdir()
    rule = config["criteria"]
    results = {}
    shared = []
    for key, case in config["cases"].items():
        synthetic = "variant" in case
        stage = "extra" if synthetic else "graph"
        pairs = _rounds(folder, config_file, config, stage, key, out)
        primary = compare(pairs, rule)
        failures = _problems(pairs, rule)
        row = dict(pairs=pairs, primary=primary, flags=failures)
        if synthetic:
            failures.extend(
                k for k, v in primary.items() if v["status"] in ("regressed", "missing")
            )
            if failures:
                shared.append(key)
        else:
            failures.extend(k for k, v in primary.items() if v["status"] != "improved")
            soak = _rounds(folder, config_file, config, "soak", key, out)
            row["soak"] = soak[0]
            failures.extend("soak-" + k for k in _problems(soak, rule))
        results[key] = row
    for name in config["plans"]:
        row = results[name]
        row["eligible"] = not (row["flags"] or shared)
    return dict(freeze=digest(config_file), shared_blockers=shared, cases=results)


def supplement(config_file: Path, folder: Path, out: Path) -> dict:
    """低速档只报告可重复的容量下界，不能替换原始测量或签发准入。"""
    config = read(config_file)
    if "supplement" not in config:
        raise ValueError("需独立锁定补测配置")
    out.mkdir()
    results = {}
    for key in config["cases"]:
        pairs = _rounds(folder, config_file, config, "graph", key, out)
        lower = {}
        for side in ("python", "rust"):
            levels = [pair[side]["capacity"] for pair in pairs]
            noisy = any("noise" in pair[side]["flags"] for pair in pairs)
            lower[side] = min(levels) if all(levels) and not noisy else None
        results[key] = dict(pairs=pairs, lower=lower)
    return dict(freeze=digest(config_file), supplement=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--supplement", action="store_true")
    args = parser.parse_args()
    summary = (supplement if args.supplement else evaluate)(args.config, args.folder, args.out)
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
