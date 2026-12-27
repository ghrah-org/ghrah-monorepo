# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""检查对照的来源、失败传播和隔离边界，不要求开发机安装 Rust。"""

import hashlib
import json
import sys
from collections import Counter

import kernel_parity as parity
import pytest
from _kernel_artifact import HOST, PROGRAM, VECTORS, verify
from _kernel_process import KernelTarget, digest, launch_test_kernel, select_target


def test_scenario_index_and_source_lock():
    inputs = parity._inputs()
    assert inputs["contract_lock"]["upstream_commit"]
    nodes = parity._cases()
    assert Counter(nodes.values()) == {"transport": 17, "lifecycle": 32}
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


@pytest.fixture
def artifact(tmp_path):
    binary = tmp_path / PROGRAM
    binary.write_bytes(b"native")
    binary.chmod(0o755)
    files = dict.fromkeys(
        ("Cargo.lock", "Cargo.toml", "rust-toolchain.toml", "src/main.rs"), "b" * 64
    )
    body = {
        "schema": 1,
        "package": PROGRAM,
        "version": "0.1.0",
        "target": HOST,
        "rustc": f"host: {HOST}\n",
        "features": [],
        "profile": "release",
        "vectors_sha256": VECTORS,
        "license": "Apache-2.0",
        "licenses_sha256": "e" * 64,
        "source": {
            "commit": "a" * 40,
            "files": files,
            "manifest_sha256": hashlib.sha256(
                json.dumps(files, sort_keys=True).encode()
            ).hexdigest(),
        },
        "tests": ["passed"],
        "binary": {"path": PROGRAM, "mode": 0o755, "size": 6, "sha256": digest(binary)},
    }
    receipt = tmp_path / "receipt.json"
    receipt.write_text(json.dumps(body))
    return binary, receipt, digest(receipt)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux 宿主候选")
def test_only_explicit_artifact_is_accepted(artifact):
    assert verify(*artifact)["binary"]["path"] == PROGRAM


@pytest.mark.parametrize(
    "field,value",
    [
        ("target", "aarch64-unknown-linux-gnu"),
        ("schema", 2),
        ("version", "0.2.0"),
        ("vectors_sha256", "0" * 64),
        ("features", ["timing"]),
        ("source", None),
        ("tests", []),
    ],
)
def test_incompatible_receipt_even_when_pinned(artifact, field, value):
    binary, receipt, _ = artifact
    body = json.loads(receipt.read_bytes())
    body[field] = value
    receipt.write_text(json.dumps(body))
    with pytest.raises(ValueError):
        verify(binary, receipt, digest(receipt))


@pytest.mark.skipif(sys.platform != "linux", reason="Linux 文件模式")
@pytest.mark.parametrize("change", ["replace", "noexec", "receipt", "link"])
def test_replaced_artifact(artifact, change):
    binary, receipt, _ = artifact
    if change == "replace":
        binary.write_bytes(b"edited")
    elif change == "noexec":
        binary.chmod(0o644)
    elif change == "receipt":
        receipt.write_bytes(receipt.read_bytes() + b" ")
    else:
        original = binary.rename(binary.with_suffix(".other"))
        binary.symlink_to(original)
    with pytest.raises(ValueError):
        verify(*artifact)


@pytest.mark.parametrize("omit", ["--rust-binary", "--rust-receipt", "--rust-receipt-sha256"])
def test_partial_arguments_never_build_or_fallback(monkeypatch, artifact, omit):
    flags = dict(
        zip(("--rust-binary", "--rust-receipt", "--rust-receipt-sha256"), artifact, strict=True)
    )
    flags.pop(omit)
    argv = [
        "kernel_parity.py",
        "--out",
        "unused",
        *(str(x) for pair in flags.items() for x in pair),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        parity.main()
    assert exc.value.code == 2


@pytest.mark.skipif(sys.platform != "linux", reason="依赖 /proc 进程映像")
async def test_different_running_executable_is_reaped(tmp_path):
    script = tmp_path / "wrapper"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(8)\n")
    script.chmod(0o755)
    target = KernelTarget(script, digest(script))
    with select_target(target), pytest.raises(RuntimeError, match="实际内核映像"):
        await launch_test_kernel()
    assert not target.processes
