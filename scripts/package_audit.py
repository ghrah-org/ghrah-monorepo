# SPDX-License-Identifier: Apache-2.0
"""对照旧运行计划、精确包选择、已安装代和内核登记回执。"""

import json
import tomllib
from copy import deepcopy
from pathlib import Path

from ghrah_toolchain.package_assembly import select_distribution
from ghrah_toolchain.package_release import verify_release_inputs
from ghrah_toolchain.runtime_plan import assemble_runtime_plan
from manifest_release import _equal, _registrations, _sha, release_index
from mei.index import Index
from mei.installation import open_snapshot
from mei.package_distribution import bind_distribution, distribution_documents
from mei.package_runtime import verify_packages


def _members(base: Path, ref: str) -> list[str]:
    folder = (base / ref).resolve(strict=True)
    if not folder.is_relative_to(base.resolve()) or not folder.is_dir():
        raise ValueError(f"资源目录超出发布范围 {ref}")
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def semantics(plan: dict, root: Path) -> dict:
    """消除代内路径和记录格式差异，保留所有实例、配置、授权与界面行为。"""
    row = deepcopy(plan)
    for field in ("schema", "components", "packages", "assembly", "source_commit"):
        row.pop(field, None)
    wheels = {value: key for key, value in row["wheels"].items()}
    row["wheels"] = {k: Path(v).name for k, v in row["wheels"].items()}
    for role in ("kernel", "manager"):
        row["system"][role] = wheels[row["system"][role]]
    for service in (row["services"] | row["templates"]).values():
        ref = service["definition"]
        ref.pop("path")
        entry = service["entry"]
        entry["path"] = wheels[entry["path"]]
        for key, value in service["configuration"].items():
            service["configuration"][key] = _sha(root / value)
        for projection in service["projections"]:
            if projection["kind"] == "release-path":
                path = projection["path"]
                projection["path"] = _members(root, path)
                if projection["to"] == "/executors/subject/artifact_root":
                    projection["contents"] = {p: _sha(root / path / p) for p in projection["path"]}
    for publication in row.get("observer_publications", {}).values():
        publication["assets"] = _members(root, publication["assets"])
    return row


def compare(previous: Path, current: Path) -> None:
    """仅允许最小引导的所有者和模块迁移，其余差异精确定位。"""
    before = semantics(json.loads((previous / "runtime-plan.json").read_bytes()), previous)
    after = semantics(json.loads((current / "runtime-plan.json").read_bytes()), current)
    if before["id"] == "core-minimal":
        service = before["services"]["minimal-agent"]
        _equal("ghrah.minimal_agent", service["entry"]["module"], "原引导模块")
        _equal("ghrah-core", service["definition"]["component"], "原引导所有者")
        _equal("ghrah-core", service["entry"]["path"], "原引导 wheel")
        service["definition"]["component"] = "ghrah-minimal-agent"
        service["entry"].update(module="ghrah_minimal_agent", path="ghrah-minimal-agent")
        extra = after["wheels"].pop("ghrah-minimal-agent")
        if not extra.startswith("ghrah_minimal_agent-"):
            raise ValueError("缺少独立引导 wheel")
    _equal(before, after, "runtime-plan")


def _inspect(name: str, batch: Path, layout: Path, observed: Path) -> dict:
    work = batch / "replay" / name
    generation = (batch / "instances" / name / "current").resolve(strict=True)
    release = work / "release"
    file = generation / "runtime-plan.json"
    plan = json.loads(file.read_bytes())
    _equal(3, plan["schema"], "运行描述版本")
    _equal(name, plan["id"], "发行版身份")
    _equal(_sha(release / file.name), _sha(file), "安装代运行计划")
    _equal(layout.read_bytes(), verify_release_inputs(release, plan), "装配声明")
    verify_packages(release, plan)
    catalog = verify_packages(generation, plan)
    meta = plan["assembly"]
    declaration = tomllib.loads(layout.read_text(encoding="utf-8"))
    with open_snapshot(work / "root") as snapshot:
        selection = select_distribution(snapshot, name)
        _equal(
            snapshot.identity(),
            (meta["root"], meta["revision"], meta["snapshot_target"]),
            "快照身份",
        )
        _equal(snapshot.pins()[name], meta["profile"], "组合包")
        lock, inputs = distribution_documents(snapshot, name, declaration)
        _equal(json.loads(lock), meta["lock"], "成员锁")
        _equal(json.loads(inputs), meta["inputs"], "运行输入")
        _equal(snapshot.distribution(name), (lock, inputs), "组合包内容")
        for key, filename in (
            ("layout", "packages.toml"),
            ("requirements", "runtime-requirements.txt"),
        ):
            (content,) = snapshot.resource(name, key, "file").values()
            _equal(content, (release / filename).read_bytes(), key)
        for member in selection.members:
            expected = {"package": snapshot.metadata(member), "files": snapshot.files(member)}
            _equal(expected, plan["packages"][member], member)
    graph, uses = bind_distribution(declaration, layout, generation / "packages", catalog)
    _equal(uses, meta["uses"], "资源用途")
    rebuilt = assemble_runtime_plan(
        graph, generation, plan["source_commit"], {}, packages=plan["packages"]
    )
    _equal(rebuilt | {"assembly": meta}, plan, "装配复算")
    evidence = json.loads((observed / name / "observed.json").read_bytes())[name]
    _equal(["ready", "stopped"], evidence["events"], "运行事件")
    registered = _registrations(evidence, plan, _sha(file))
    http = {}
    for key, publication in plan.get("observer_publications", {}).items():
        module = publication["descriptor"]["module"]
        http[f"/components/{key}/{module}"] = _sha(generation / publication["assets"] / module)
        for item in plan["services"][publication["target"]]["projections"]:
            if item["to"] == "/web_root":
                http["/"] = _sha(generation / item["path"] / "index.html")
            if item["to"] == "/style_root":
                http["/shell/theme.css"] = _sha(generation / item["path"] / "theme.css")
    _equal(http, evidence["http"], "已发布资源")
    return {
        "generation": generation.name,
        "snapshot": meta["revision"],
        "profile": meta["profile"],
        "members": selection.members,
        "registered": registered,
        "services": meta["inputs"]["services"],
        "templates": sorted(plan["templates"]),
        "publications": sorted(plan.get("observer_publications", {})),
        "resources": meta["inputs"]["resources"],
        "boot": plan["boot"],
        "access": plan["access"],
        "defaults": {key: s["settings"] for key, s in plan["services"].items()},
        "http": evidence["http"],
    }


def audit_packages(repo: Path, batch: Path, previous: Path, observed: Path) -> dict:
    """以迁移前已保存的发行版集合为基准，拒绝漏版、漏服务或重复发行身份。"""
    baseline = release_index(previous)
    layouts = {}
    for file in sorted((repo / "examples").glob("*/packages.toml")):
        name = tomllib.loads(file.read_text(encoding="utf-8"))["id"]
        if name in layouts:
            raise ValueError(f"发行版身份重复 {name}")
        layouts[name] = file
    if not baseline:
        raise ValueError("缺少旧版对照")
    _equal(sorted(baseline), sorted(layouts), "对照发行版集合")
    releases = release_index(batch / "releases")
    _equal(sorted(layouts), sorted(releases), "装配集合")
    editions, definitions, owners = {}, {}, {}
    for name, file in layouts.items():
        result = _inspect(name, batch, file, observed)
        compare(baseline[name], batch / "instances" / name / "current")
        original = releases[name]
        compare(baseline[name], original)
        original_plan = json.loads((original / "runtime-plan.json").read_bytes())
        verify_packages(original, original_plan)
        _equal(file.read_bytes(), verify_release_inputs(original, original_plan), "初次装配声明")
        for item in (
            "distribution-lock.json",
            "distribution-inputs.json",
            "runtime-requirements.txt",
            "packages.toml",
        ):
            _equal(
                _sha(original / item),
                _sha(batch / "replay" / name / "release" / item),
                f"{name}.{item}",
            )
        editions[name] = result
        for ref in result["services"].values():
            key = ref["definition"]
            _equal(definitions.setdefault(key, ref["package"]), ref["package"], f"{key}.交付者")
        for key, pin in result["members"].items():
            _equal(owners.setdefault(key, pin), pin, f"{key}.跨版身份")
    index = Index.load(batch / "index")
    if not index.binary:
        raise ValueError("需要新格式索引")
    index.verify()
    expected = [*owners.values(), *(row["profile"] for row in editions.values())]
    _equal(
        sorted(pin["sha256"] for pin in expected),
        sorted(entry["sha256"] for entry in index.entries if not entry["yanked"]),
        "软件源可安装归档集合",
    )
    return {"definitions": definitions, "members": owners, "distributions": editions}
