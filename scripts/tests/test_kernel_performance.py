# SPDX-License-Identifier: Apache-2.0
"""负载分母、跨段回收、成对比较和缺证据拒绝。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kernel_performance"))
from assess import _recovery, compare, evaluate, metrics  # noqa: E402
from evidence import timing  # noqa: E402
from traffic import RECORD  # noqa: E402

RULE = dict(
    primary=["capacity"],
    improvement_pct=[10],
    regression_pct=[5],
    completion=0.9999,
    control_completion=1,
    control_p99_ms=20,
    fd_kernel_delta=0,
    fd_group_delta=2,
    pss_drift_mib=[8, 24],
    recovery_sec=5,
    recovery_consecutive=3,
)


def _records(root, rows):
    (root / "load.bin").write_bytes(b"".join(RECORD.pack(*r) for r in rows))
    (root / "load.json").write_text(
        json.dumps(dict(total=3, errors={"LIMIT": 1}, failures={"LIMIT": 1}, peak_pending=2))
    )


def test_reorder_limit_and_drain(tmp_path: Path) -> None:
    """突发的迟到回执保留在突发分母，后到先回按序号配对。"""
    _records(tmp_path, [(1, 10, 10, 1), (2, 30, 1000, 0), (0, 200, 1_030_000, 0)])
    r = timing(
        tmp_path, [dict(label="burst", seconds=1, rate=2), dict(label="recover", seconds=1, rate=1)]
    )
    assert r["total"] == 3 and r["ok"] == 2
    burst = r["phases"]["burst"]
    assert burst["errors"] == {"LIMIT": 1}
    assert burst["p99"] == 1030 and burst["drain_ms"] == 30
    assert r["phases"]["recover"]["p99"] == 1


@pytest.mark.parametrize(
    "rows",
    [
        [(1, 0, 10, 1), (0, 0, 10, 0)],
        [(1, 0, 10, 1), (1, 0, 10, 0), (0, 0, 10, 0)],
        [(0, 100, 10, 0), (1, 0, 10, 1), (2, 0, 10, 0)],
        [(0, 0, 10, 0), (1, 0, 10, 0), (2, 0, 10, 0)],
    ],
)
def test_corrupt_rows(tmp_path: Path, rows: list) -> None:
    """缺失、重复、倒置耗时、错误总数不一致均中止重放。"""
    _records(tmp_path, rows)
    with pytest.raises(ValueError):
        timing(tmp_path, [dict(label="base", seconds=1, rate=3)])


def test_wait_for_three_seconds_after_drain() -> None:
    """突发排空前以及存在失败的秒均不能计入恢复。"""
    ok = dict(ok=100, count=100, p99=5)
    parts = dict(base=ok, burst={"drain_ms": 21}, recover={"per_second": [ok] * 6})
    assert _recovery(parts, RULE) == 4
    parts["recover"]["per_second"][2] = dict(ok=99, count=100, p99=1)
    assert _recovery(parts, RULE) == 6


@pytest.mark.parametrize(
    ("levels", "status"),
    [
        ([111, 112, 130], "improved"),
        ([100, 130, 150], "unproven"),
        ([101, 110, 111], "unproven"),
        ([None, 110, 115], "missing"),
        ([92, 92, 120], "regressed"),
        ([95, 95, 95], "unproven"),
    ],
)
def test_paired_threshold(levels: list, status: str) -> None:
    """同时考虑门槛、轮间偏差和逐对方向。"""
    pairs = [dict(python=dict(capacity=100), rust=dict(capacity=v)) for v in levels]
    assert compare(pairs, RULE)["capacity"]["status"] == status


def test_capacity_cannot_jump_and_soak_is_independent() -> None:
    """跳档不能绕过失败，稳态漂移、待办和控制请求单独判定。"""
    item = dict(ok=1000, count=1000, p99=4, p999=9, late99_ms=1, rate=100, errors={})
    phases = dict(
        base=item,
        burst=dict(item, drain_ms=20),
        recover=dict(per_second=[item] * 6),
        rate1=dict(item, rate=200),
        rate2=dict(item, ok=999, rate=300),
        rate3=dict(item, rate=400),
    )
    role = dict(peak=5, pss=4, cpu_pct=10, fd_delta=0, drift=9)
    data = dict(
        load=dict(phases=phases, errors={}),
        control=dict(p99=5, ok=99, total=100),
        resources=dict(roles=dict(kernel=role, group=role), gap_ms=251),
        pending=1,
    )
    case = dict(p99_ms=20, p999_ms=50)
    assert metrics(data, case, RULE, soak=False)["capacity"] == 200
    assert set(metrics(data, case, RULE, soak=True)["flags"]) == {"control", "pending", "drift"}


def test_no_partial_or_supplement_decision(tmp_path: Path) -> None:
    """专项缺失与补测配置均不能判定正式切换。"""
    config = tmp_path / "freeze.json"
    for c in (dict(cases={}, plans={}), dict(supplement="lower")):
        config.write_text(json.dumps(c))
        with pytest.raises(ValueError, match="完整"):
            evaluate(config, tmp_path, tmp_path / "out")
    with pytest.raises(ValueError, match="三对"):
        compare([], RULE)


def test_within_backend_noise_overrides_floor() -> None:
    """三对均跨过固定底线时，仍要高于自身三轮的中位绝对偏差。"""
    pairs = [
        dict(python=dict(capacity=a), rust=dict(capacity=b))
        for a, b in [(100, 126), (130, 150), (160, 181)]
    ]
    result = compare(pairs, RULE)["capacity"]
    assert min(result["paired_pct"]) > 10
    assert result["noise"] > result["median_pct"]
    assert result["status"] == "unproven"


def test_lower_latency_has_opposite_direction() -> None:
    """较低的耗时为收益，一次反向也不计入可重复改善。"""
    rule = {**RULE, "primary": ["p99"]}
    pairs = [dict(python=dict(p99=4), rust=dict(p99=b)) for b in [3, 3, 3]]
    assert compare(pairs, rule)["p99"]["status"] == "improved"
    pairs[2]["rust"]["p99"] = 4.1
    assert compare(pairs, rule)["p99"]["status"] == "unproven"


@pytest.mark.parametrize(
    ("file", "keys", "value", "reason"),
    [
        ("plan.json", ("config",), "foreign", "安装代"),
        ("plan.json", ("identity", "sha256"), "foreign", "原生回收"),
        ("plan.json", ("identity", "affinity"), [99], "CPU 绑定"),
        ("plan.json", ("steps", 1, "rate"), 1, "负载"),
        ("events.json", (1, "domains_live"), 1, "原生回收"),
        ("events.json", (1, "children_reaped"), False, "原生回收"),
        ("after.json", ("policy_requests",), [{}], "待处理请求"),
        ("after.json", ("domains", 0, "pid"), 1, "服务重启"),
        ("reaped", (), [], "整组进程"),
    ],
)
def test_changed_real_evidence(
    monkeypatch: pytest.MonkeyPatch, file: str, keys: tuple, value: object, reason: str
) -> None:
    """仅在内存里改变实测回执，逐个验证拒绝原因。"""
    import os

    import evidence

    directory = os.getenv("GHRAH_PERFORMANCE_EVIDENCE")
    if not directory:
        pytest.skip("需要实测回执")
    root = Path(directory)
    config = root / "freeze.json"
    folder = root / "measured/graph-0-core-minimal-rust"
    read = evidence.read

    def changed(path):
        data = read(path)
        if path == folder / file:
            if not keys:
                return value
            item = data
            for key in keys[:-1]:
                item = item[key]
            item[keys[-1]] = value
        return data

    monkeypatch.setattr(evidence, "read", changed)
    with pytest.raises(ValueError, match=reason):
        evidence.inspect_run(
            folder, read(config), evidence.digest(config), "graph", "core-minimal", "rust"
        )
