# SPDX-License-Identifier: Apache-2.0
"""从核验过的制品重建运行计划，对照发布代与可选的真实登记证据。"""

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

from ghrah_toolchain.runtime_plan import assemble_runtime_plan
from mei.component_build import verify_component_artifacts
from mei.distribution import Distribution
from mei.inputs import artifact_digest


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def differences(expected: object, actual: object, field: str) -> Iterator[str]:
    """逐字段列出结构或值不同的位置，保留数组顺序且区分整数和布尔值。"""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            name = f"{field}.{key}"
            if key not in expected or key not in actual:
                yield name
            else:
                yield from differences(expected[key], actual[key], name)
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            yield field
        else:
            for i, (a, b) in enumerate(zip(expected, actual, strict=True)):
                yield from differences(a, b, f"{field}[{i}]")
    elif type(expected) is not type(actual) or expected != actual:
        yield field


def _equal(expected: object, actual: object, field: str) -> None:
    mismatch = next(differences(expected, actual, field), None)
    if mismatch:
        raise ValueError(f"{mismatch}: 与声明或核验记录不一致")


def release_index(root: Path) -> dict[str, Path]:
    """以运行计划 ID 寻址，目录名不必等于发行版 ID。"""
    index = {}
    for path in sorted(root.glob("*/runtime-plan.json")):
        key = json.loads(path.read_bytes())["id"]
        if key in index:
            raise ValueError(f"{path}:id: 重复发行版 {key}")
        index[key] = path.parent
    return index


def _registrations(evidence: dict, plan: dict, digest: str) -> list[str]:
    _equal(digest, evidence["plan_sha256"], "registrations.plan_sha256")
    observed = evidence["services"]
    # 证据只保留实际登记的契约、动作与域匹配结果，禁止写出可用的句柄。
    if not isinstance(observed, dict):
        raise ValueError("registrations.services: 需要按实例列出回执")
    _equal(sorted(plan["boot"]), sorted(observed), "registrations.services")
    for name, item in observed.items():
        field = f"registrations.services.{name}"
        schemes = plan["services"][name]["schemes"]
        _equal(schemes, item["schemes"], f"{field}.schemes")
        _equal(sorted(schemes), sorted(item["handle_names"]), f"{field}.handle_names")
        domain = item["domain_id"]
        if not isinstance(domain, str) or not domain:
            raise ValueError(f"{field}.domain_id: 缺少登记域")
        _equal(
            {s: domain for s in schemes}, item["reference_domains"], f"{field}.reference_domains"
        )
    return sorted(observed)


def verify_release(
    root: Path,
    dist: Distribution,
    commit: str,
    evidence: dict | None,
) -> dict:
    """校验构建回执、制品、服务定义与整份派生计划，不执行被测服务。"""
    plan_file = root / "runtime-plan.json"
    receipt = json.loads((root / "build-receipt.json").read_bytes())
    _equal(1, receipt["schema"], "build-receipt.schema")
    _equal(commit, receipt["source_commit"], "build-receipt.source_commit")
    records = receipt["components"]
    _equal(sorted(dist.components), sorted(records), "build-receipt.components")
    deliveries = {}
    digests = {}
    for name, component in dist.components.items():
        directory = root / "components" / name
        label = f"components.{name}"
        if directory.resolve() != directory or any(f.is_symlink() for f in directory.rglob("*")):
            raise ValueError(f"{label}: 交付目录包含链接")
        record = verify_component_artifacts(directory)
        source = component.data
        row = records[name]
        requested = dist.data["components"][name].get("git", {}).get("commit", commit).lower()
        _equal(requested, row["requested_commit"], f"{label}.requested_commit")
        _equal(record["commit"], row["producer_commit"], f"{label}.producer_commit")
        if row["action"] not in ("build", "reuse"):
            raise ValueError(f"{label}.action: 未知构建方式")
        if row["action"] == "build":
            _equal(requested, record["commit"], f"{label}.commit")
        deps = source.get("build", {}).get("depends_on", [])
        upstream = {
            dep: {k: records[dep][k] for k in ("manifest_sha256", "artifacts_sha256")}
            for dep in deps
        }
        _equal(upstream, row["dependencies"], f"{label}.dependencies")
        _equal(
            sorted(deps), sorted(record["dependency_manifests"]), f"{label}.dependency_manifests"
        )
        if row["action"] == "build":
            _equal(
                {k: v["manifest_sha256"] for k, v in upstream.items()},
                record["dependency_manifests"],
                f"{label}.dependency_manifests",
            )
        for key in ("id", "version", "license"):
            _equal(source.get(key), record.get(key), f"{label}.{key}")
        _equal(source["schema"], record["component_schema"], f"{label}.component_schema")
        _equal(_sha(component.path), record["manifest_sha256"], f"{label}.manifest_sha256")
        _equal(sorted(source["artifacts"]), sorted(record["artifacts"]), f"{label}.artifacts")
        for key, spec in source["artifacts"].items():
            artifact = record["artifacts"][key]
            for attr in ("kind", "format", "task"):
                _equal(spec.get(attr), artifact.get(attr), f"{label}.artifacts.{key}.{attr}")
            if "task" not in spec and spec.get("format") in (
                "ghrah-service",
                "config-file",
                "toml-defaults",
                "json-schema",
            ):
                (src,) = component.root.glob(spec["path"])
                _equal(
                    _sha(src), _sha(directory / artifact["path"]), f"{label}.artifacts.{key}.path"
                )
        digests[name] = _sha(directory / "manifest.json")
        _equal(digests[name], row["manifest_sha256"], f"{label}.receipt.manifest_sha256")
        _equal(
            artifact_digest(directory, record), row["artifacts_sha256"], f"{label}.artifacts_sha256"
        )
        deliveries[name] = (directory, record)
    built = Distribution(dist.path, dist.data, dist.components, deliveries)
    built.check()
    expected = assemble_runtime_plan(built, root, commit, digests)
    actual = json.loads(plan_file.read_bytes())
    _equal(expected, actual, str(plan_file))
    digest = _sha(plan_file)
    registrations = None if evidence is None else _registrations(evidence, actual, digest)
    return {
        "plan_sha256": digest,
        "plan": actual,
        "receipts": records,
        "registrations": registrations,
    }
