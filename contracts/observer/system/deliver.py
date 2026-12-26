# SPDX-License-Identifier: Apache-2.0
"""分别构建 Observer 系统包，校验归档清单和干净环境安装，再一起交付。"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BACKEND = "ghrah-observer-backend"
SHELL = "ghrah-observer"
TARGET = "linux-x86_64"
KERNEL = "9628b9aea036ff04466b5d7e570f5010c34e4f027d7330e28f3691cc515af4d3"
RECIPES = {BACKEND: ROOT / BACKEND / "ghrah/recipe.toml", SHELL: ROOT / "ghrah/observer-web.toml"}


def _sha(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _commit() -> str:
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise ValueError("正式交付需要干净检出，试构建请使用 --development")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def _build(name: str, source: str | None, work: Path, output: Path) -> dict:
    folder = work / name
    args = ["mei", "recipe", "build", RECIPES[name], "--out", folder]
    if not source:
        args.append("--development")
    subprocess.run(args, cwd=work, check=True)
    build = folder / "build.json"
    info = json.loads(build.read_bytes())
    if (
        not info["offline"]
        or info["target"] != TARGET
        or info["source_mode"] != ("commit" if source else "development")
        or (source and any(s["commit"] != source for s in info["sources"].values()))
    ):
        raise ValueError(f"{name} 构建目标或来源不一致")
    (archive,) = (folder / "archives").glob("*.ghpkg")
    identity = {"file": archive.name, "sha256": _sha(archive), "size": archive.stat().st_size}
    if info["archives"] != {name: identity}:
        raise ValueError(f"{name} 归档与回读记录不一致")
    control = folder / "packages" / name / "control"
    meta = json.loads((control / "package.json").read_bytes())
    files = json.loads((control / "files.json").read_bytes())
    if meta["id"] != name or meta["target"] != TARGET or meta["license"] != "Apache-2.0":
        raise ValueError(f"{name} 身份或许可证异常")
    dependency = "ghrah-kernel" if name == BACKEND else BACKEND
    minimum = 4 if name == BACKEND else 7
    if meta["requires"] != [{"id": dependency, "version": "=0.1.0-alpha.0", "revision": minimum}]:
        raise ValueError(f"{name} 运行依赖与交付基线不符")
    for item in files:
        if _sha(folder / "stage" / item["path"]) != item["sha256"]:
            raise ValueError(f"{name} 文件与清单不一致")
    shutil.copyfile(archive, output / archive.name)
    shutil.copyfile(build, output / f"{name}.build.json")
    return {
        **identity,
        **{k: meta[k] for k in ("version", "revision", "requires", "artifacts", "license")},
        "files": files,
    }


def _verify_web(package: dict, work: Path) -> None:
    members = {
        "web/shell/": ("shell", ["app.js", "style.css", "index.html", "vue.js"]),
        "web/theme/": ("style", ["theme.css", "tokens.json"]),
    }
    expected = {path + file for path, (_, files) in members.items() for file in files}
    if (
        {f["path"] for f in package["files"] if f["size"]} != expected
        or len(package["files"]) != len(expected)
        or package["artifacts"]
        != [
            {"path": path, "format": "web-assets", "export": key}
            for path, (key, _) in members.items()
        ]
    ):
        raise ValueError("壳或主题导出不完整")
    tokens = work / SHELL / "stage/web/theme/tokens.json"
    if tokens.read_bytes() != (ROOT / "ghrah-web-style/tokens.json").read_bytes():
        raise ValueError("默认主题与声明不一致")


def _verify_backend(package: dict, work: Path, output: Path, kernel: Path, wheels: Path) -> None:
    stage = work / BACKEND / "stage"
    (wheel,) = (stage / "lib/observer").glob("*.whl")
    service = stage / "services/observer.toml"
    if package["artifacts"] != [
        {"path": f"lib/observer/{wheel.name}", "format": "wheel", "name": "wheel"},
        {"path": "services/observer.toml", "format": "ghrah-service"},
    ]:
        raise ValueError("后端导出与服务入口不一致")
    if {f["path"] for f in package["files"]} != {
        "services/observer.toml",
        f"lib/observer/{wheel.name}",
    } or service.read_bytes() != (ROOT / BACKEND / service.name).read_bytes():
        raise ValueError("后端文件或服务声明不一致")
    env = work / "env"
    py = env / "bin/python"
    lock = HERE / "runtime-linux-x86_64.txt"
    subprocess.run(
        ["uv", "venv", "--offline", "--python", sys.executable, env], cwd=work, check=True
    )
    install = ["uv", "pip", "install", "--offline", "--no-index", "--python", py]
    subprocess.run(
        [*install, "--find-links", wheels, "--require-hashes", "-r", lock], cwd=work, check=True
    )
    subprocess.run([*install, "--no-deps", kernel, wheel], cwd=work, check=True)
    subprocess.run(["uv", "pip", "check", "--python", py], cwd=work, check=True)
    subprocess.run([py, "-I", "-B", HERE / "check_install.py", service], cwd=work, check=True)
    for path in (service, wheel, lock):
        shutil.copyfile(path, output / path.name)


def main() -> None:
    """选取单包或成对交付，通过所有检查后才创建最终输出。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=("backend", "web"))
    parser.add_argument("--kernel-wheel", type=Path)
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    dest = args.out.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("请使用尚不存在的交付目录")
    if args.only != "web":
        if not args.kernel_wheel or not args.wheelhouse:
            parser.error("后端验收需要 --kernel-wheel 和 --wheelhouse")
        kernel = args.kernel_wheel.resolve(strict=True)
        wheels = args.wheelhouse.resolve(strict=True)
        if _sha(kernel) != KERNEL or not wheels.is_dir():
            parser.error("Kernel wheel 与验收基线不符或本地依赖目录无效")
    for key in (
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
        "PYTHONPATH",
        "NODE_PATH",
        "PYTHONOPTIMIZE",
    ):
        os.environ.pop(key, None)
    os.environ.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", SOURCE_DATE_EPOCH="315532800")
    source = None if args.development else _commit()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as scratch,
        tempfile.TemporaryDirectory(dir=dest.parent) as stage,
    ):
        work = Path(scratch)
        output = Path(stage) / "release"
        output.mkdir()
        packages = {}
        receipt = {
            "schema": 1,
            "source": source,
            "source_mode": "commit" if source else "development",
            "target": TARGET,
            "packages": packages,
        }
        if args.only != "web":
            packages[BACKEND] = _build(BACKEND, source, work, output)
            _verify_backend(packages[BACKEND], work, output, kernel, wheels)
            receipt["kernel_wheel_sha256"] = KERNEL
        if args.only != "backend":
            packages[SHELL] = _build(SHELL, source, work, output)
            _verify_web(packages[SHELL], work)
            receipt["pnpm_lock_sha256"] = _sha(ROOT / "ghrah-observer-web/pnpm-lock.yaml")
        if not args.only:
            backend = packages[BACKEND]
            expected = {
                "id": BACKEND,
                "version": "=" + backend["version"],
                "revision": backend["revision"],
            }
            if packages[SHELL]["requires"] != [expected]:
                raise ValueError("Web 壳所需的最低后端修订与本组不符")
        if source and _commit() != source:
            raise ValueError("构建期间检出发生变化")
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        sums = "".join(f"{_sha(p)}  {p.name}\n" for p in sorted(output.iterdir()))
        (output / "SHA256SUMS").write_text(sums)
        output.rename(dest)


if __name__ == "__main__":
    main()
