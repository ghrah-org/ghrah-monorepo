# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Linux 宿主内核对照。两次独立 pytest 会话共享场景、调用方和提供方。"""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from _kernel_artifact import verify
from _kernel_process import KernelTarget, digest, select_target

import ghrah_kernel

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[1]
CONTRACT = ROOT / "contracts/kernel/parity/v1"


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _tree(folder: Path, pattern: str) -> str:
    rows = {p.relative_to(folder).as_posix(): digest(p) for p in sorted(folder.rglob(pattern))}
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def _inputs() -> dict:
    lock = json.loads((CONTRACT / "source.lock.json").read_bytes())
    if Path(ghrah_kernel.__file__).resolve().parent != ROOT / "ghrah-kernel/src/ghrah_kernel":
        raise RuntimeError("请使用本工作树的 Python SDK")
    assets = {"ghrah-kernel/tests/fixtures/mechanism-e1-interop.json"}
    for extension in ("shared-mapping", "rpc-payload"):
        assets.update(
            p.relative_to(ROOT).as_posix()
            for p in (ROOT / "contracts/kernel" / extension / "v1").glob("*.json")
        )
    if lock["schema"] != 1 or lock["sha256"].keys() != assets:
        raise RuntimeError("契约文件集合与来源锁不一致")
    for file, expected in lock["sha256"].items():
        if digest(ROOT / file) != expected:
            raise RuntimeError(f"契约与来源锁不符 {file}")
    sdk = _tree(ROOT / "ghrah-kernel/src", "*.py")
    if sdk != lock["python_source_sha256"]:
        raise RuntimeError("Python 内核与 SDK 源码已变化，请显式复核对照版本")
    return {
        "contract_lock": lock,
        "scenarios_sha256": digest(CONTRACT / "scenarios.json"),
        "tests_sha256": _tree(TESTS, "*.py"),
        "manager_sha256": _tree(ROOT / "ghrah-service-manager/src", "*.py"),
        "manager_fixture_sha256": digest(ROOT / "ghrah-service-manager/tests/fixture_manifest.py"),
        "names_sha256": digest(ROOT / "ghrah-kernel/component.toml"),
        "uv_lock_sha256": digest(ROOT / "uv.lock"),
    }


def _cases() -> dict[str, str]:
    manifest = json.loads((CONTRACT / "scenarios.json").read_bytes())
    nodes = {f"ghrah-kernel/tests/{row['node']}": row["group"] for row in manifest["cases"]}
    if len(nodes) != len(manifest["cases"]) or set(nodes.values()) != {"transport", "lifecycle"}:
        raise ValueError("场景索引缺组、含未知组或重复节点")
    return nodes


class _Recorder:
    def __init__(self, target: KernelTarget):
        self.target = target
        self.results: dict[str, dict] = {}

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item):
        """每个节点记录独立的启动证据，禁止未经过测试入口的用例混入对照。"""
        start = len(self.target.processes)
        row: dict[str, Any] = {"phases": {}}
        self.results[item.nodeid] = row
        with select_target(self.target):
            result = yield
        row["processes"] = self.target.processes[start:]
        return result

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """保留首个失败位置、异常和全部阶段结果。"""
        row = self.results[report.nodeid]
        row["phases"][report.when] = report.outcome
        if not report.passed:
            row.setdefault("error", str(report.longrepr))
            if report.location:
                row["location"] = report.location


def _worker(backend: str, out: Path, target: KernelTarget) -> int:
    sys.path[:0] = [str(TESTS / "integration"), str(ROOT / "ghrah-service-manager/tests")]
    from _kernel_observations import observe
    from _kernel_start import startup

    runs = _Recorder(target)
    nodes = _cases()
    code = pytest.main(
        ["-c", str(ROOT / "pyproject.toml"), "-q", "--tb=line", "-p", "no:cacheprovider", *nodes],
        plugins=[runs],
    )
    _write(out / f"{backend}-tests.json", runs.results)
    if code not in (0, 1) or runs.results.keys() != nodes.keys():
        raise RuntimeError("测试收集或执行不完整")
    for name, row in runs.results.items():
        phases = row["phases"]
        if (
            not row["processes"]
            or phases.get("setup") != "passed"
            or phases.get("teardown") != "passed"
            or phases.get("call") not in {"passed", "failed"}
        ):
            raise RuntimeError(f"缺少有效进程或测试阶段记录 {name}")
    target.processes.clear()
    with select_target(target):
        boot = asyncio.run(startup(target))
    _write(out / f"{backend}-startup.json", {"cases": boot, "processes": target.processes})
    target.processes.clear()
    with select_target(target):
        observations = asyncio.run(asyncio.wait_for(observe(), timeout=30))
    if len(target.processes) != 2:
        raise RuntimeError("补充观测缺少实际进程记录")
    _write(
        out / f"{backend}-observations.json",
        {"actual": observations, "processes": target.processes},
    )
    return 0


def _probe(backend: str, out: Path, target: KernelTarget) -> int:
    # 单独进程在任何夹具导入前固定能力，避免污染普通回归中的禁用场景。
    os.environ.update(
        GHRAH_SHARED_MAPPING="1",
        GHRAH_SHARED_MAPPING_LEGACY="0",
        GHRAH_MAPPING_WINDOW_BYTES="8192",
        GHRAH_MAPPING_OBJECTS="1",
        GHRAH_KERNEL_IPC="nonblocking",
        GHRAH_PYTHON_CALLER_IPC="nonblocking",
    )
    sys.path.insert(0, str(TESTS / "integration"))
    from _kernel_probes import expected, mapping_cases, rpc_cases

    async def observe():
        async with asyncio.timeout(60):
            return await rpc_cases() | await mapping_cases()

    with select_target(target):
        actual = asyncio.run(observe())
    oracle = expected()
    if len(actual) != 27 or actual.keys() != oracle.keys() or len(target.processes) != 2:
        raise RuntimeError("探针数量或进程身份不完整")
    _write(
        out / f"{backend}-probes.json",
        {"actual": actual, "expected": oracle, "processes": target.processes},
    )
    return 0


def _compare(out: Path) -> int:
    def read(backend, kind):
        return json.loads((out / f"{backend}-{kind}.json").read_bytes())

    groups = _cases()
    results = {}
    invalid = False
    for kind in ("tests", "probes", "startup"):
        py, rs = read("python", kind), read("rust", kind)
        if kind == "tests":
            py = {k: v["phases"]["call"] for k, v in py.items()}
            rs = {k: v["phases"]["call"] for k, v in rs.items()}
            expected = dict.fromkeys(py, "passed")
        elif kind == "probes":
            expected = py["expected"]
            py, rs = py["actual"], rs["actual"]
        else:
            py, rs = py["cases"], rs["cases"]
            expected = py
        if py.keys() != rs.keys():
            raise RuntimeError(f"{kind} 对照集合不一致")
        invalid |= py != expected
        for key in py:
            group = groups[key] if kind == "tests" else kind
            results.setdefault(group, {})[key] = {
                "python": py[key],
                "rust": rs[key],
                "expected": expected[key],
                "passed": py[key] == rs[key] == expected[key],
            }
    _write(out / "summary.json", results)
    failures = 0
    for name, rows in results.items():
        passed = sum(row["passed"] for row in rows.values())
        print(f"{name} {passed}/{len(rows)}")
        failures += len(rows) - passed
    return 2 if invalid else int(bool(failures))


def main() -> int:
    """只从外部制品运行双端对照。返回 0 全过，1 仍有差异，2 无效。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--rust-binary", required=True, type=Path)
    parser.add_argument("--rust-receipt", required=True, type=Path)
    parser.add_argument("--rust-receipt-sha256", required=True)
    parser.add_argument("--worker", choices=["tests", "probes"], help=argparse.SUPPRESS)
    parser.add_argument("--backend", choices=["python", "rust"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "linux" or platform.machine() != "x86_64":
        parser.error("需要 Linux x86_64 和启用断言的 Python")
    if bool(args.worker) != bool(args.backend):
        parser.error("子任务须绑定一个后端")
    out = args.out.resolve()
    binary = args.rust_binary.absolute()
    receipt = args.rust_receipt.absolute()
    trusted = args.rust_receipt_sha256
    os.chdir(ROOT)
    for key in list(os.environ):
        if key.startswith(("GHRAH_", "PYTEST_")):
            del os.environ[key]
    candidate = verify(binary, receipt, trusted)
    artifacts = {"python": digest(Path(sys.executable)), "rust": candidate["binary"]["sha256"]}
    inputs = {
        **_inputs(),
        "artifacts": artifacts,
        "python": sys.version,
        "rust_receipt_sha256": trusted,
        "rust_receipt": candidate,
    }
    if args.worker:
        if inputs != json.loads((out / "inputs.json").read_bytes()):
            raise RuntimeError("子任务输入与父进程不符")
        target = KernelTarget(binary if args.backend == "rust" else None, artifacts[args.backend])
        worker = _worker if args.worker == "tests" else _probe
        return worker(args.backend, out, target)
    out.mkdir(parents=True, exist_ok=False)
    _write(out / "inputs.json", inputs)
    for backend in artifacts:
        for kind in ("tests", "probes"):
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(Path(__file__).resolve()),
                    "--out",
                    str(out),
                    "--worker",
                    kind,
                    "--backend",
                    backend,
                    "--rust-binary",
                    str(binary),
                    "--rust-receipt",
                    str(receipt),
                    "--rust-receipt-sha256",
                    trusted,
                ],
                check=True,
            )
    if verify(binary, receipt, trusted) != candidate or any(
        inputs[k] != v for k, v in _inputs().items()
    ):
        raise RuntimeError("测试期间源码或制品已变化")
    code = _compare(out)
    observations = {
        b: json.loads((out / f"{b}-observations.json").read_bytes())["actual"] for b in artifacts
    }
    expected = {
        "domains_live": 3,
        "missing_live": [],
        "missing_final": [],
        "nonzero_final": [],
        "duplicate_domain": "INVALID_ARGUMENT",
        "shutdown_after_close": {"accepted": False, "code": "INVALID_HANDLE"},
        "exit": 0,
    }
    if observations["python"] != expected:
        return 2
    return max(code, int(observations["rust"] != expected))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
