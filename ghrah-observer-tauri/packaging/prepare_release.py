# SPDX-License-Identifier: Apache-2.0
"""将主发行版中可移植的成员交给 mei 分包，在目标机器原生装配。"""

import argparse
import json
import shutil
import tempfile
import tomllib
from pathlib import Path
from zipfile import ZipFile

import tomlkit
from ghrah_toolchain.distribution_packages import assemble_release, pack_release
from ghrah_toolchain.package_release import check_requirements, verify_release_inputs
from mei.application.offline import apply, preview
from mei.application.packaging import stage_static
from mei.archive_writer import write_batch
from mei.index import build_index
from mei.native_artifact import execution_target, target_parts
from mei.package_allocation import encode_record
from mei.package_runtime import verify_packages
from mei.recipe import load_recipe

ROOT = Path(__file__).resolve().parents[2]
MANAGER = "ghrah-service-manager"
LAYOUT = "packages.toml"
PINS = "runtime-requirements.txt"


def _portable(path: Path) -> None:
    if not path.name.endswith("-py3-none-any.whl"):
        raise ValueError(f"不支持非通用 wheel {path}")
    with ZipFile(path) as wheel:
        for name in wheel.namelist():
            if name.lower().endswith((".so", ".pyd", ".dylib", ".dll", ".exe")):
                raise ValueError(f"wheel 含原生文件 {name}")


def _project(
    source: Path, plan: dict, directory: Path, replacements: dict[str, dict[str, Path]], target: str
) -> None:
    definitions = {}
    for recipe in ("subject-project", "extensions", "recipe"):
        definitions.update(tomllib.loads((ROOT / f"ghrah/{recipe}.toml").read_text())["packages"])
    stage = []
    packages = {}
    for name, entry in plan["packages"].items():
        meta = entry["package"]
        definition = definitions[name]
        if meta["hooks"] or definition.get("hooks") or meta["version"] != definition["version"]:
            raise ValueError(f"仅支持无脚本且与配方版本匹配的成员 {name}")
        updates = replacements.get(name, {})
        if meta["revision"] > definition["revision"] or (
            not updates and meta["revision"] != definition["revision"]
        ):
            raise ValueError(f"成员修订号与配方不匹配 {name}")
        if updates.keys() - {item["path"] for item in entry["files"]}:
            raise ValueError(f"原发行版缺少指定制品 {name}")
        if any(
            a["format"] not in {"wheel", "web-assets", "ghrah-service", "ability-definitions"}
            for a in meta["artifacts"]
        ):
            raise ValueError(f"不支持跨平台交付的制品类型 {name}")
        packages[name] = definition
        for item in entry["files"]:
            path = item["path"]
            original = source / "packages" / name / path
            if item["mode"] != 0o644:
                raise ValueError(f"不支持可执行制品 {path}")
            if path in updates:
                replacement = updates[path]
                if not replacement.is_file() or replacement.is_symlink():
                    raise ValueError(f"必须提供普通文件 {replacement}")
                if (
                    original.read_bytes() != replacement.read_bytes()
                    and definition["revision"] <= meta["revision"]
                ):
                    raise ValueError(f"制品变更须提高修订号 {name}")
                original = replacement
            if path.endswith(".whl"):
                _portable(original)
            dest = directory / name / path
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(original, dest)
            stage.append({"from": f"recipe/{name}/{path}", "to": path})
    if replacements.keys() - packages.keys():
        raise ValueError("发行版缺少要更新的成员")
    recipe = {
        "kind": "packaging",
        "schema": 3,
        "targets": [target],
        "packages": packages,
        "stage": stage,
    }
    (directory / "recipe.toml").write_text(tomlkit.dumps(recipe), encoding="utf-8")


def _prepare(
    source: Path, manager: Path, target: str, out: Path, observer: Path | None, shell: Path | None
) -> None:
    plan = json.loads((source / "runtime-plan.json").read_bytes())
    if plan["schema"] != 3 or plan["id"] != "ghrah" or "observer" not in plan["boot"]:
        raise ValueError("需要包含 Observer 的 ghrah Schema 3 发行版")
    verify_release_inputs(source, plan)
    verify_packages(source, plan)
    check_requirements((source / PINS).read_bytes(), plan["wheels"])
    if manager.name != Path(plan["system"]["manager"]).name:
        raise ValueError("管理器版本与发行版不符")
    replacements = {MANAGER: {f"lib/service-manager/{manager.name}": manager}}
    if observer and shell:
        replacements["ghrah-observer-backend"] = {f"lib/observer/{observer.name}": observer}
        replacements["ghrah-observer"] = {
            f"web/shell/{name}": shell / name
            for name in ("app.js", "style.css", "index.html", "vue.js")
        }
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        _project(source, plan, work / "ghrah", replacements, target)
        stage_static(load_recipe(work), work / "stage")
        write_batch(work / "stage/packages", work / "archives")
        build_index(out / "index", list((work / "archives").glob("*.ghpkg")))
    for name in (LAYOUT, PINS):
        shutil.copyfile(source / name, out / name)
    shutil.copyfile(__file__, out / "prepare_release.py")
    (out / "origin.json").write_bytes(
        encode_record({"target": target, "source": plan["source_commit"]})
    )


def _install(index: Path, root: Path, names: list[str]) -> int:
    options = dict(root=root, root_id="ghrah", index=index)
    selection = preview("add", names, **options)
    if not selection["compatible"]:
        raise ValueError(selection["diagnostics"])
    receipt = apply(
        "add", names, **options, plan=encode_record(selection["plan"]), operation="initial"
    )
    return receipt["revision"]


def _assemble(source: Path, out: Path, revision: int) -> None:
    target = json.loads((source / "origin.json").read_bytes())["target"]
    if target_parts(target) != target_parts(execution_target())[:2]:
        raise ValueError("须在目标机器上生成发行版")
    layout = source / LAYOUT
    members = tomllib.loads(layout.read_text(encoding="utf-8"))["members"]
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        work = Path(temp)
        rev = _install(source / "index", work / "build", members)
        assemble_release(
            work / "build",
            "ghrah",
            work / "candidate",
            layout=layout,
            requirements=source / PINS,
            revision=rev,
        )
        pack_release(work / "candidate", work / "profile", revision)
        archives = [*(source / "index").rglob("*.ghpkg"), *(work / "profile").glob("*.ghpkg")]
        build_index(out / "index", archives)
        rev = _install(out / "index", work / "replay", ["ghrah"])
        assemble_release(work / "replay", "ghrah", out / "release", revision=rev)
    for name in (LAYOUT, PINS):
        if (source / name).read_bytes() != (out / "release" / name).read_bytes():
            raise ValueError(f"复装结果与原始声明不符 {name}")


def main() -> None:
    """分别在来源平台和实际运行平台调用，不修改原发行版。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--release", type=Path, required=True)
    prepare.add_argument("--manager", type=Path, required=True)
    prepare.add_argument("--observer-wheel", type=Path)
    prepare.add_argument("--shell", type=Path)
    prepare.add_argument("--platform", choices=["linux-x86_64", "windows-x86_64"], required=True)
    assemble = commands.add_parser("assemble")
    assemble.add_argument("--source", type=Path, required=True)
    assemble.add_argument("--revision", type=int, required=True)
    for command in (prepare, assemble):
        command.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "prepare":
        if bool(args.observer_wheel) != bool(args.shell):
            prepare.error("--observer-wheel 和 --shell 必须同时提供")
        _prepare(
            args.release.resolve(),
            args.manager,
            args.platform,
            args.out.resolve(),
            args.observer_wheel,
            args.shell,
        )
    else:
        _assemble(args.source.resolve(), args.out.resolve(), args.revision)


if __name__ == "__main__":
    main()
