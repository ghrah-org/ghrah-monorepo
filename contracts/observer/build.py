# SPDX-License-Identifier: Apache-2.0
"""只从指定的接口文件构建发布客户端与宿主类型，不安装工作区。"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CLIENT = HERE / "client"
WEB = ROOT / "ghrah-observer-web"
BACKEND = ROOT / "ghrah-observer-backend"


def _wheel(stage: Path, out: Path) -> Path:
    # 客户端与完整后端共享同一份实现。旧导入使用子包，避免覆盖后端的 publication.py。
    stage.mkdir()
    shutil.copyfile(CLIENT / "pyproject.toml", stage / "pyproject.toml")
    shutil.copyfile(ROOT / "LICENSE", stage / "LICENSE")
    package = stage / "ghrah_observer_client"
    package.mkdir()
    shutil.copyfile(BACKEND / "src/ghrah_observer_backend/publication.py", package / "__init__.py")
    (package / "py.typed").touch()
    adapter = stage / "ghrah_observer_backend/publication"
    adapter.mkdir(parents=True)
    shutil.copyfile(CLIENT / "compat.py", adapter / "__init__.py")
    subprocess.run(
        [
            "uv",
            "build",
            "--wheel",
            "--no-sources",
            "--python",
            sys.executable,
            "--build-constraints",
            str(CLIENT / "build-constraints.txt"),
            "--out-dir",
            str(out),
        ],
        cwd=stage,
        check=True,
    )
    (wheel,) = out.glob("ghrah_observer_client-*.whl")
    return wheel


def _host(stage: Path, out: Path) -> Path:
    stage.mkdir()
    manifest = WEB / "host/package.json"
    metadata = json.loads(manifest.read_bytes())
    shell = json.loads((WEB / "package.json").read_bytes())
    if (
        metadata["name"] != shell["name"]
        or shell["exports"]["./host"]["types"] != "./src/host-contract.ts"
    ):
        raise ValueError("类型归档与宿主入口不一致")
    shutil.copyfile(manifest, stage / "package.json")
    shutil.copyfile(WEB / "src/host-contract.ts", stage / "host-contract.d.ts")
    shutil.copyfile(ROOT / "LICENSE", stage / "LICENSE")
    archive = out / f"ghrah-observer-web-{metadata['version']}.tgz"
    subprocess.run(["pnpm", "pack", "--out", str(archive)], cwd=stage, check=True)
    return archive


def main() -> None:
    """分别或一起构建两个独立制品，把内容摘要和可运行样本交付给消费方。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--only", choices=("client", "host"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("输出目录必须为空")
    with TemporaryDirectory() as temp:
        root = Path(temp)
        out = root / "release"
        out.mkdir()
        samples = ["publication.json"]
        if args.only is None:
            shutil.copyfile(HERE / "README.md", out / "README.md")
        if args.only != "host":
            wheel = _wheel(root / "client", root / "wheels")
            shutil.copyfile(wheel, out / wheel.name)
            samples.append("check.py")
        if args.only != "client":
            archive = _host(root / "host", out)
            samples.extend(("package.json", "pnpm-lock.yaml", "demo.ts", "limits.ts", "check.mjs"))
            manifest = json.loads((HERE / "sample/package.json").read_bytes())
            if manifest["devDependencies"]["@ghrah/observer-web"] != f"file:../{archive.name}":
                raise ValueError("请更新样本中的类型归档引用与依赖锁")
        (out / "sample").mkdir()
        for name in samples:
            shutil.copyfile(HERE / "sample" / name, out / "sample" / name)
        entries = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(out).as_posix()}\n"
            for path in sorted(out.rglob("*"))
            if path.is_file()
        ]
        (out / "SHA256SUMS").write_text("".join(entries), encoding="utf-8", newline="\n")
        shutil.copytree(out, output, dirs_exist_ok=True)


if __name__ == "__main__":
    main()
