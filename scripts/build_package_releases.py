# SPDX-License-Identifier: Apache-2.0
"""在空目录内从指定成员归档生成发行版和可独立复装的本地源。"""

import argparse
import json
import subprocess
import tomllib
from pathlib import Path

from ghrah_toolchain.distribution_packages import assemble_release, pack_release
from mei.application.offline import apply, preview
from mei.index import build_index
from mei.installation import open_snapshot
from mei.package_allocation import encode_record
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]


def _pins(snapshot, dest: Path) -> None:
    workspace = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["workspace"]
    native = {
        parse_wheel_filename(Path(a["path"]).name)[0]
        for name in snapshot.pins()
        for a in snapshot.metadata(name)["artifacts"]
        if a["format"] == "wheel"
    }
    # 独立示例只依赖已选中的 Kernel。额外的第三方依赖必须先进入原生锁。
    packages = sorted(native & set(workspace["members"]))
    if not packages:
        raise ValueError("发行版缺少已锁定的引导工程")
    args = [arg for name in packages for arg in ("--package", name)]
    data = subprocess.check_output(
        [
            "uv",
            "export",
            "--offline",
            "--locked",
            "--no-dev",
            "--no-emit-workspace",
            "--no-hashes",
            "--no-header",
            "--no-annotate",
            *args,
        ],
        cwd=ROOT,
    )
    dest.write_bytes(data)


def install_selection(index: Path, root: Path, names: list[str], identity: str) -> dict:
    """在全新根提交一次明确预览过的选择，返回安装回执。"""
    if root.exists() or root.is_symlink():
        raise ValueError(f"需要独立的新安装根 {root}")
    options = dict(root=root, root_id=identity, index=index)
    result = preview("add", names, **options)
    if not result["compatible"]:
        raise ValueError(result["diagnostics"])
    return apply("add", names, **options, plan=encode_record(result["plan"]), operation="initial")


def build(out: Path, archives: list[Path], layouts: list[Path], revision: int) -> None:
    """为每版分别求解，先核验所有成员归属，再输出一个可复装的源。"""
    if revision < 1:
        raise ValueError("组合包修订号须为正整数")
    out.mkdir(parents=True)
    source = out / "members"
    build_index(source, archives)
    selected = set()
    profiles = []
    for layout in layouts:
        declaration = tomllib.loads(layout.read_text(encoding="utf-8"))
        name = declaration["id"]
        if not name or name in {".", ".."} or Path(name).name != name:
            raise ValueError("无效的发行版 ID")
        work = out / "build" / name
        work.mkdir(parents=True)
        root = work / "device"
        receipt = install_selection(source, root, declaration["members"], name)
        (work / "receipt.json").write_bytes(encode_record(receipt))
        pins = work / "requirements.txt"
        with open_snapshot(root) as snapshot:
            if set(declaration["members"]) != snapshot.pins().keys():
                raise ValueError(f"{name} 声明未覆盖实际闭包")
            selected.update(p["sha256"] for p in snapshot.pins().values())
            _pins(snapshot, pins)
        release = out / "releases" / name
        result = assemble_release(
            root, name, release, layout=layout, requirements=pins, revision=receipt["revision"]
        )
        pack_release(release, work / "profile", revision)
        profiles.extend((work / "profile").glob("*.ghpkg"))
        print(name, len(result["packages"]), "个成员", flush=True)
    if selected != {
        p["sha256"] for p in json.loads((source / "index.json").read_bytes())["packages"]
    }:
        raise ValueError("禁止把未被任何发行版选中的归档放入发行源")
    build_index(out / "index", [*archives, *profiles])


def main() -> None:
    """显式传入已验成员归档和要生成的版本。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--profile-revision", type=int, required=True)
    parser.add_argument("--layout", type=Path, action="append", required=True)
    parser.add_argument("archives", type=Path, nargs="+")
    args = parser.parse_args()
    build(args.out.resolve(), args.archives, args.layout, args.profile_revision)


if __name__ == "__main__":
    main()
