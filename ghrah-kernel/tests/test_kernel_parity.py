# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""检查对照的来源、失败传播和隔离边界，不要求开发机安装 Rust。"""

import json
from collections import Counter

import kernel_parity as parity
import pytest
from _kernel_process import KernelTarget, launch_test_kernel, select_target


def test_scenario_index_and_source_lock():
    inputs = parity._inputs()
    assert inputs["contract_lock"]["upstream_commit"]
    nodes = parity._cases()
    assert Counter(nodes.values()) == {"transport": 17, "lifecycle": 15}
    for node in nodes:
        path, test = node.split("::")
        assert f"def {test.split('[')[0]}(" in (parity.ROOT / path).read_text(encoding="utf-8")


@pytest.mark.parametrize("corruption", ["missing", "vector", "sdk"])
def test_reject_unlocked_inputs(tmp_path, monkeypatch, corruption):
    lock = json.loads((parity.CONTRACT / "source.lock.json").read_bytes())
    key = next(iter(lock["sha256"]))
    if corruption == "missing":
        del lock["sha256"][key]
    elif corruption == "vector":
        lock["sha256"][key] = "0" * 64
    else:
        lock["python_source_sha256"] = "0" * 64
    (tmp_path / "source.lock.json").write_text(json.dumps(lock))
    monkeypatch.setattr(parity, "CONTRACT", tmp_path)
    with pytest.raises(RuntimeError):
        parity._inputs()


async def test_reject_binary_mismatch_before_spawn(tmp_path):
    binary = tmp_path / "kernel"
    binary.write_bytes(b"modified")
    target = KernelTarget(binary, "0" * 64)
    with select_target(target), pytest.raises(RuntimeError, match="摘要"):
        await launch_test_kernel()
    assert not target.processes


@pytest.mark.parametrize(("python", "rust", "code"), [(1, 1, 0), (1, 2, 1), (2, 2, 2)])
def test_fixed_expectation_prevents_common_regression(tmp_path, python, rust, code):
    node = next(iter(parity._cases()))
    for backend, observed in [("python", python), ("rust", rust)]:
        for kind, result in {
            "tests": {node: {"phases": {"call": "passed"}}},
            "probes": {"actual": {"count": observed}, "expected": {"count": 1}},
            "startup": {"cases": {"empty": True}},
        }.items():
            (tmp_path / f"{backend}-{kind}.json").write_text(json.dumps(result))
    assert parity._compare(tmp_path) == code
