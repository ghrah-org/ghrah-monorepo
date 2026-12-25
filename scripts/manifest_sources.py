# SPDX-License-Identifier: Apache-2.0
"""按 Git 来源隔离清单，扫描时不执行构建任务或访问网络。"""

import os
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from pathlib import Path


def _git(repo: Path, *args: str, output=None) -> bytes:
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", repo, *args],
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
        stdout=output or subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise ValueError(f"{repo}: {os.fsdecode(result.stderr).strip()}")
    return result.stdout or b""


def tracked_tree(repo: Path, root: Path) -> str:
    """只复制当前工作树已跟踪的内容，避免未跟踪文件意外满足引用。"""
    if _git(repo, "rev-parse", "--show-prefix").strip():
        raise ValueError(f"{repo}: 需要仓库根目录")
    commit = _git(repo, "rev-parse", "--verify", "HEAD").decode().strip()
    root.mkdir()
    deleted = set(_git(repo, "ls-files", "-z", "--deleted").split(b"\0"))
    for raw in _git(repo, "ls-files", "-z").split(b"\0"):
        if not raw or raw in deleted:
            continue
        rel = Path(os.fsdecode(raw))
        src = repo / rel
        if src.resolve() != src or not src.is_file():
            raise ValueError(f"{rel}: 需要已跟踪的普通文件，拒绝链接、子模块和缺失文件")
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, target)
    return commit


def _pinned_tree(repo: Path, commit: str, root: Path) -> None:
    # 提交号在发行版 Schema 验证后才进入 Git，绝不使用映射目录的工作树内容。
    sha = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").decode().strip()
    if sha != commit:
        raise ValueError(f"{repo}: git.commit 必须精确指向提交 {commit}")
    with tempfile.TemporaryFile() as output:
        _git(repo, "archive", "--format=tar", sha, output=output)
        output.seek(0)
        with tarfile.open(fileobj=output) as archive:
            for member in archive:
                if not (member.isfile() or member.isdir()):
                    raise ValueError(f"{member.name}: 外部归档不接受链接或特殊文件")
                archive.extract(member, root, filter="data")


def inventory(root: Path) -> dict:
    """按 TOML 结构分类，保留旧清单、测试夹具及未参与装配的文件清单。"""
    result = {
        k: []
        for k in (
            "component",
            "service",
            "distribution",
            "legacy_component",
            "legacy_distribution",
            "fixtures",
            "other",
        )
    }
    for path in sorted(root.rglob("*.toml")):
        rel = path.relative_to(root)
        try:
            doc = tomllib.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"{rel}: {exc}") from exc
        kind = doc.get("kind")
        if kind not in ("component", "service", "distribution"):
            if doc.get("schema") in (1, 2) and "components" in doc and not kind:
                kind = "legacy_distribution"
            elif (
                doc.get("schema") in (1, 2)
                and not kind
                and "id" in doc
                and ("build" in doc or "artifacts" in doc)
            ):
                kind = "legacy_component"
            elif "schema" in doc and (
                "artifacts" in doc or "schemes" in doc or "components" in doc
            ):
                raise ValueError(f"{rel}:kind: 无法识别的清单类型 {kind!r}")
            else:
                kind = "other"
        name = rel.as_posix()
        if {"fixtures", "tests"} & set(rel.parts[:-1]) and kind != "other":
            result["fixtures"].append({"path": name, "kind": kind})
        else:
            result[kind].append(name)
    return result


@dataclass
class Source:
    """一份仓库快照的局部名字空间。组件与服务都按规范化路径追溯。"""

    root: Path
    revision: str
    files: dict
    components: dict = field(default_factory=dict)
    definitions: dict = field(default_factory=dict)
    owners: dict = field(default_factory=dict)
    legacy_inputs: dict = field(default_factory=dict)
    input_digests: dict = field(default_factory=dict)

    def validate(self) -> None:
        """复用 mei 检查每份正式声明，包含未被任何发行版选用的声明。"""
        from mei.component import load_component
        from mei.service import check_service_artifacts, load_service

        for rel in self.files["service"]:
            self.definitions[rel] = load_service(self.root / rel)
        ids = {}
        for rel in self.files["component"]:
            component = load_component(self.root / rel, root=self.root)
            data = component.data
            name = data["id"]
            if name in ids:
                raise ValueError(f"{rel}:id: 重复组件 {name}，另一份为 {ids[name]}")
            ids[name] = rel
            self.components[rel] = component
            scope = self._inputs(rel)
            local = {}
            for key, spec in data["artifacts"].items():
                label = f"{rel}:artifacts.{key}"
                service = spec.get("format") == "ghrah-service"
                if service and (spec["kind"] != "assets" or "task" in spec):
                    raise ValueError(f"{label}: 正式服务须引用可追溯的单个源码 assets 文件")
                if "task" in spec:
                    continue
                matches = list(scope.glob(spec["path"]))
                if not matches:
                    if scope != self.root and any(self.root.glob(spec["path"])):
                        raise ValueError(f"{label}.path: {spec['path']} 未纳入 build.source_inputs")
                    raise ValueError(f"{label}.path: 找不到 {spec['path']}")
                if not service:
                    continue
                if len(matches) != 1 or not matches[0].is_file():
                    raise ValueError(f"{label}.path: 服务制品必须是单个 TOML")
                path = matches[0].relative_to(scope).as_posix()
                if path not in self.definitions:
                    raise ValueError(f"{label}.path: {path} 不是正式服务定义")
                if path in self.owners:
                    raise ValueError(f"{label}.path: 重复交付 {path}，已有 {self.owners[path]}")
                definition = self.definitions[path]
                sid = definition["id"]
                if sid in local:
                    raise ValueError(f"{path}:id: 组件 {name} 内重复定义 {sid}，已有 {local[sid]}")
                local[sid] = path
                self.owners[path] = {"component": name, "manifest": rel, "artifact": key}
                check_service_artifacts(definition, data["artifacts"], path)

    def check_owners(self) -> None:
        """先诊断错误的组件引用，再报告失去交付者的服务。"""
        orphan = sorted(self.definitions.keys() - self.owners.keys())
        if orphan:
            raise ValueError(f"{orphan[0]}:id: 孤立服务，缺少组件交付声明")

    def _inputs(self, rel: str) -> Path:
        from mei.inputs import scope_snapshot

        component = self.components[rel]
        if not component.data.get("build", {}).get("source_inputs"):
            return self.root
        scope = self.root.parent / "inputs" / self.root.name / str(len(self.components))
        scope.parent.mkdir(parents=True, exist_ok=True)
        _, self.input_digests[rel] = scope_snapshot(component, scope)
        legacy = self.files["legacy_component"] + self.files["legacy_distribution"]
        legacy += [f["path"] for f in self.files["fixtures"]]
        for name in legacy:
            if (scope / name).is_file():
                self.legacy_inputs.setdefault(name, set()).add(component.data["id"])
        return scope

    def report(self) -> dict:
        """输出组件、制品归属、动作与后端专用字段的位置。"""
        components = {}
        for rel, component in self.components.items():
            data = component.data
            artifacts = data["artifacts"].values()
            components[data["id"]] = {
                "path": rel,
                "source_sha256": self.input_digests.get(rel),
                "declaration": data,
                "resources_only": all(
                    a["kind"] == "assets" and a.get("format") != "ghrah-service" for a in artifacts
                ),
                "definitions": sorted(
                    v["artifact"] for v in self.owners.values() if v["component"] == data["id"]
                ),
            }
        return {
            "commit": self.revision,
            "files": self.files,
            "components": components,
            "services": {
                p: {
                    **self.owners[p],
                    "declaration": s,
                    "lifecycle_only": all(
                        rule["contract"] == "ghrah.service-lifecycle/v1"
                        for rule in s["schemes"].values()
                    ),
                }
                for p, s in self.definitions.items()
            },
            "legacy_inputs": {k: sorted(v) for k, v in self.legacy_inputs.items()},
        }


class Sources:
    """外部仓只读显式映射的本地对象库，缺少映射时保留待核验状态。"""

    def __init__(self, local: Source, repos: dict[str, Path]) -> None:
        self.trees = {"local": local}
        self.repos = repos

    def resolve(self, path: Path) -> tuple:
        """按发行版所选组件和所在仓库复核依赖与定义引用。"""
        from mei.distribution import Distribution, load_distribution

        local = self.trees["local"]
        dist = load_distribution(path, root=local.root)
        components = dist.components.copy()
        origins = {}
        for name, ref in dist.data["components"].items():
            field = f"{path}:components.{name}"
            source = "local"
            if git := ref.get("git"):
                url, sha = git["url"], git["commit"].lower()
                if url not in self.repos:
                    continue
                source = f"{url}@{sha}"
                if source not in self.trees:
                    root = local.root.parent / f"external-{len(self.trees)}"
                    try:
                        _pinned_tree(self.repos[url], sha, root)
                    except ValueError as exc:
                        raise ValueError(f"{field}.git.commit: {sha}: {exc}") from exc
                    tree = Source(root, sha, inventory(root))
                    tree.validate()
                    self.trees[source] = tree
                component = self.trees[source].components.get(Path(ref["manifest"]).as_posix())
                if not component or component.data["id"] != name:
                    raise ValueError(
                        f"{field}.manifest: {source} 未交付同名正式组件 {ref['manifest']}"
                    )
                components[name] = component
            tree = self.trees[source]
            rel = components[name].path.relative_to(tree.root).as_posix()
            if rel not in tree.components:
                raise ValueError(f"{field}.manifest: 非正式组件 {rel}")
            origins[name] = source
        graph = {name: set() for name in dist.data["components"]}
        for name, c in components.items():
            deps = set(c.data.get("build", {}).get("depends_on", []))
            if missing := deps - graph.keys():
                raise ValueError(f"{c.path}:build.depends_on: 未选入 {sorted(missing)}")
            graph[name] = deps
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError(f"{path}:build.depends_on: 跨仓循环依赖 {exc.args[1]}") from exc
        resolved = Distribution(path, dist.data, components)
        resolved.check()
        return resolved, origins
