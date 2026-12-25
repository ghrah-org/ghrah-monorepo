# SPDX-License-Identifier: Apache-2.0
"""核查已跟踪的组件、服务和发行版。仅检查，不执行构建或登记。"""

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from zipfile import BadZipFile

from manifest_sources import Source, Sources, inventory, tracked_tree


def _arguments() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--repo", type=Path, default=Path(__file__).resolve().parents[1], help="Git 工作树根目录"
    )
    p.add_argument("--inventory-only", action="store_true", help="仅用标准库盘点，不执行契约校验")
    p.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="URL=REPO",
        help="将声明的外仓 URL 映射到本地 Git 对象库，可重复",
    )
    p.add_argument(
        "--require-resolved", action="store_true", help="存在待核对的外部组件或服务时失败"
    )
    p.add_argument("--releases", type=Path, help="完整发布目录集合，含每版的运行计划和构建回执")
    p.add_argument("--release-id", help="只核验指定发行版的交付，其他发行版仍检查源码")
    p.add_argument("--registrations", type=Path, help="按发行版 ID 提供与计划摘要绑定的登记证据")
    p.add_argument("--report", type=Path, help="写入可重复比较的 JSON 报告")
    p.add_argument("--baseline", type=Path, help="与同模式生成的报告比较，差异返回 1")
    p.add_argument("--package-batch", type=Path, help="组合包复装、实例与发行目录")
    p.add_argument("--previous-releases", type=Path, help="迁移前的运行计划和文件")
    p.add_argument("--observed", type=Path, help="按发行版记录的实际启动结果目录")
    a = p.parse_args()
    paths = (a.package_batch, a.previous_releases, a.observed)
    if any(paths) and (
        not all(paths) or a.inventory_only or a.source or a.releases or a.require_resolved
    ):
        p.error(
            "包迁移检查需要同时提供 --package-batch --previous-releases --observed，不能混用旧模式"
        )
    if a.inventory_only and (a.releases or a.source or a.require_resolved or a.baseline):
        p.error("仅盘点模式不能代替契约或交付检查")
    if a.registrations and not a.releases:
        p.error("--registrations 需要 --releases")
    if a.release_id and not a.releases:
        p.error("--release-id 需要 --releases")
    if a.baseline and a.report and a.report.resolve() == a.baseline.resolve():
        p.error("报告不能覆盖对照文件")
    return a


def _mappings(refs: list[str]) -> dict[str, Path]:
    mappings = {}
    for ref in refs:
        url, sep, repo = ref.partition("=")
        if not sep or not url or not repo or url in mappings:
            raise ValueError(f"--source 需要唯一的 URL=REPO: {ref}")
        mappings[url] = Path(repo).resolve(strict=True)
    return mappings


def _describe(dist, origins: dict, sources: Sources) -> dict:
    metadata = dist.metadata()
    selected = {}
    for key, choice in dist.instances.items():
        definition = dist.definitions.get(key)
        location = None
        if definition:
            root = sources.trees[origins[choice["component"]]].root
            location = dist.definition_paths[key].relative_to(root).as_posix()
        selected[key] = {
            "role": "service" if key in dist.services else "template",
            "component": choice["component"],
            "artifact": choice["definition"],
            "definition": definition["id"] if definition else None,
            "path": location,
            "startup": key in dist.data["boot"]["enabled"],
        }
    access = dist.access()
    return {
        "origins": origins,
        "declaration": dist.data,
        "instances": selected,
        "access": access,
        "pending_components": metadata["unresolved_components"],
        "pending_definitions": metadata["unresolved_service_definitions"],
        "counts": {
            "components": len(dist.data["components"]),
            "services": len(dist.services),
            "templates": len(dist.templates),
            "boot": len(dist.data["boot"]["enabled"]),
            "actions": sum(
                len(s["actions"]) for d in dist.definitions.values() for s in d["schemes"].values()
            ),
            "bindings": sum(len(s.get("bindings", {})) for s in dist.services.values()),
            "grants": sum(len(row["actions"]) for row in access),
            "projections": sum(len(v) for v in dist.data.get("projections", {}).values()),
            "observer": len(dist.data.get("integrations", {}).get("observer", {})),
        },
    }


def _technology(sources: Sources, editions: dict) -> dict:
    # 记录实际出现的实现选择，不把当前工具和语言清单作为准入白名单。
    backends = Counter()
    entries = Counter()
    formats = Counter()
    fields = []
    unsupported = []
    options = []

    def record(origin: str, rel: str, path: str, adapter: dict) -> str:
        name = adapter["id"]
        for field in adapter.get("options", {}):
            options.append([origin, rel, f"{path}.options.{field}", name, adapter["schema"]])
        return name

    for origin, tree in sources.trees.items():
        for rel, c in tree.components.items():
            for key, task in c.data.get("tasks", {}).items():
                if isinstance(task["backend"], dict):
                    name = record(origin, rel, f"tasks.{key}.backend", task["backend"])
                    backends[name] += 1
                    continue
                backends[task["backend"]] += 1
                for field in ("member", "script", "argv"):
                    if field in task:
                        fields.append([origin, rel, f"tasks.{key}.{field}", task["backend"]])
            for item in c.data["artifacts"].values():
                formats[item.get("format", item["kind"])] += 1
            if "uv_constraints" in c.data.get("build", {}):
                fields.append([origin, rel, "build.uv_constraints", "uv"])
        for rel, service in tree.definitions.items():
            entry = service["entry"]
            name = (
                record(origin, rel, "entry.loader", entry["loader"])
                if "loader" in entry
                else entry["type"]
            )
            entries[name] += 1
            if name == "node-script":
                unsupported.append([origin, rel, name])
            for field in ("module", "node_version"):
                if field in entry:
                    fields.append([origin, rel, f"entry.{field}", entry["type"]])
    for row in editions.values():
        for group in ("system", "services", "templates"):
            items = row["declaration"].get(group, {})
            for name, item in [("", items)] if group == "system" else items.items():
                if "runtime" in item:
                    path = ".".join(filter(None, [group, name, "runtime"]))
                    record("local", row["path"], path, item["runtime"])
                for key in ("python_version", "python_caller_ipc"):
                    if key in item:
                        field = ".".join(filter(None, [group, name, key]))
                        fields.append(["local", row["path"], field, "python"])
    return {
        "backends": backends,
        "entries": entries,
        "formats": formats,
        "specific_fields": sorted(fields),
        "shared_build_tool_fields": [f for f in sorted(fields) if f[2] == "build.uv_constraints"],
        "adapter_options": sorted(options),
        "unsupported_runtime_entries": sorted(unsupported),
    }


def _audit(args: argparse.Namespace, local: Source) -> dict:
    from manifest_release import release_index, verify_release

    sources = Sources(local, _mappings(args.source))
    local.validate()
    releases = release_index(args.releases.resolve()) if args.releases else {}
    evidence = json.loads(args.registrations.read_bytes()) if args.registrations else {}
    if not isinstance(evidence, dict):
        raise ValueError("登记证据须按发行版 ID 分组")
    if args.releases and not releases:
        raise ValueError(f"{args.releases}: 未找到发布目录")
    if args.release_id and set(releases) != {args.release_id}:
        raise ValueError(f"发布目录应仅含发行版 {args.release_id}")
    editions = {}
    for rel in local.files["distribution"]:
        dist, origins = sources.resolve(local.root / rel)
        key = dist.data["id"]
        if key in editions:
            raise ValueError(f"{rel}:id: 重复发行版 {key}，已有 {editions[key]['path']}")
        row = _describe(dist, origins, sources)
        editions[key] = row
        row["path"] = rel
        pending = row["pending_components"] + row["pending_definitions"]
        verify = args.releases and (not args.release_id or args.release_id == key)
        if pending and (args.require_resolved or verify):
            raise ValueError(f"{rel}: 未解析 {pending}，请核对 --source URL=REPO")
        row["registered"] = None
        if verify:
            if key not in releases:
                raise ValueError(f"{rel}: 缺少 {key} 的发布目录")
            if args.registrations and not isinstance(evidence.get(key), dict):
                raise ValueError(f"{rel}: 缺少 {key} 的登记证据")
            checked = verify_release(releases[key], dist, local.revision, evidence.get(key))
            row["release"] = checked
            row["registered"] = checked.pop("registrations")
    for tree in sources.trees.values():
        tree.check_owners()
    if extra := releases.keys() - editions.keys():
        raise ValueError(f"发布目录多出发行版 {sorted(extra)}")
    if extra := evidence.keys() - releases.keys():
        raise ValueError(f"登记证据多出发行版 {sorted(extra)}")
    return {
        "schema": 1,
        "sources": {key: v.report() for key, v in sources.trees.items()},
        "distributions": editions,
        "technology": _technology(sources, editions),
    }


def _summary(result: dict) -> None:
    sources = result["sources"]
    n = sum(len(t["components"]) for t in sources.values())
    m = sum(len(t["services"]) for t in sources.values())
    print(f"来源 {len(sources)}，组件 {n}，服务定义 {m}，发行版 {len(result['distributions'])}")
    for key, row in sorted(result["distributions"].items()):
        counts = row["counts"]
        registered = row["registered"]
        status = "未验证" if registered is None else str(len(registered))
        delivery = "已核验" if "release" in row else "未验证"
        print(
            f"{key} 组件 {counts['components']} 服务 {counts['services']} "
            f"模板 {counts['templates']} "
            f"动作 {counts['actions']} 授权 {counts['grants']} 开机 {counts['boot']} "
            f"交付 {delivery} 登记 {status}"
        )
        if row["pending_components"] or row["pending_definitions"]:
            print(
                "  待解析，以上仅限已知声明", row["pending_components"], row["pending_definitions"]
            )
    print(
        "构建后端",
        dict(result["technology"]["backends"]),
        "服务入口",
        dict(result["technology"]["entries"]),
    )
    technology = result["technology"]
    print(
        "通用构建区内的工具专用字段",
        len(technology["shared_build_tool_fields"]),
        "当前工具链不支持装配的入口",
        len(technology["unsupported_runtime_entries"]),
    )


def main() -> int:
    """执行只读检查。语义校验需在已安装 mei 与工具链的开发环境中运行。"""
    args = _arguments()
    with tempfile.TemporaryDirectory(prefix="manifest-audit-") as temp:
        root = Path(temp) / "source"
        try:
            if args.package_batch:
                from mei.errors import MeiError
                from package_audit import audit_packages

                try:
                    result = audit_packages(
                        args.repo, args.package_batch, args.previous_releases, args.observed
                    )
                except MeiError as exc:
                    raise ValueError(str(exc)) from exc
                for name, row in result["distributions"].items():
                    print(name, "成员包", len(row["members"]), "服务与模板", len(row["services"]))
                print("服务定义", len(result["definitions"]))
            else:
                commit = tracked_tree(args.repo.resolve(), root)
                files = inventory(root)
                if args.inventory_only:
                    result = {"commit": commit, "files": files}
                    print("仅盘点，未检查契约", {k: len(v) for k, v in files.items()})
                else:
                    try:
                        from mei.errors import MeiError
                    except ModuleNotFoundError:
                        raise ValueError(
                            "请安装 mei 和 ghrah-toolchain，或仅做 --inventory-only 盘点"
                        ) from None
                    try:
                        result = _audit(args, Source(root, commit, files))
                    except MeiError as exc:
                        raise ValueError(str(exc)) from exc
                    _summary(result)
            if args.report:
                args.report.write_text(
                    json.dumps(
                        result, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False
                    )
                    + "\n",
                    encoding="utf-8",
                )
            if args.baseline:
                from manifest_release import differences

                before = json.loads(args.baseline.read_bytes())
                changes = list(differences(before, result, "report"))
                if changes:
                    print(f"对照差异 {len(changes)} 处", file=sys.stderr)
                    for field in changes:
                        print(field, file=sys.stderr)
                    return 1
            return 0
        except (ValueError, KeyError, TypeError, OSError, ImportError, BadZipFile) as exc:
            print("检查失败", str(exc).replace(str(root) + "/", ""), file=sys.stderr)
            return 1


if __name__ == "__main__":
    sys.exit(main())
