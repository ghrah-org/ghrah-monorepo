# SPDX-License-Identifier: Apache-2.0
"""从独立检出离线构建管理器，用固定的 Kernel 交付物验收，不加载业务源码。"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[1]
KERNEL_RECEIPTS = {
    "810d0baf39a7c2dc0029ea430d7382b620234c683f45cf509620f4e1932cd267",
    "3344a6a81d4ca9ac5ef8b27546d1dea1d9bd56f15a3bc3e5b29f8e3ea76b298f",
}


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _kernel(folder: Path, recipe: dict) -> tuple[Path, Path]:
    receipt = folder / "receipt.json"
    if _sha(receipt) not in KERNEL_RECEIPTS:
        raise ValueError("Kernel 回执摘要不匹配")
    data = json.loads(receipt.read_bytes())
    kernel = data["kernel"]
    if recipe["requires"] != [
        {"id": "ghrah-kernel", "version": "=" + kernel["version"], "revision": kernel["revision"]}
    ]:
        raise ValueError("管理器要求与 Kernel 修订不匹配")
    paths = []
    for suffix in (".whl", ".ghpkg"):
        (name,) = (name for name in data["files"] if name.endswith(suffix))
        path = folder / name
        if path.is_symlink() or not path.is_file() or _sha(path) != data["files"][name]:
            raise ValueError(f"Kernel 制品与回执不匹配 {name}")
        paths.append(path)
    return paths[0], paths[1]


def _commit() -> str:
    if subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=PROJECT):
        raise ValueError("管理器含未提交改动，试构建请用 --development")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True).strip()


def _run(cwd: Path, *args: str | Path) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def _verify(work: Path, output: Path, wheel: Path, kernel: Path, args: argparse.Namespace) -> None:
    env = work / "venv"
    py = env / "bin/python"
    _run(work, "uv", "venv", "--offline", "--python", sys.executable, env)
    _run(
        work,
        "uv",
        "pip",
        "sync",
        "--offline",
        "--python",
        py,
        "--require-hashes",
        "--find-links",
        args.wheelhouse.resolve(),
        PROJECT / "tools/test-linux-x86_64.txt",
    )
    _run(work, "uv", "pip", "install", "--offline", "--python", py, "--no-deps", kernel, wheel)
    _run(work, "uv", "pip", "check", "--python", py)
    _run(
        work,
        py,
        "-I",
        "-B",
        "-c",
        "from importlib.util import find_spec; "
        "assert not any(find_spec(k) for k in ('ghrah_subject','agentconf',"
        "'ghrah_service_manager_legacy','mei','ghrah_toolchain'))",
    )
    tests = work / "tests"
    tests.mkdir()
    for name in ("test_release_files", "test_service_preflight", "test_launch_inputs"):
        shutil.copyfile(PROJECT / f"tests/{name}.py", tests / f"{name}.py")
    shutil.copytree(PROJECT / "tests/fixtures", tests / "fixtures")
    _run(work, py, "-I", "-B", "-m", "pytest", "-q", "-W", "error", tests)
    shutil.copytree(tests / "fixtures", output / "inputs")
    flags = []
    if args.mei:
        flags = ["--mei", args.mei.resolve(), "--toolchain", args.toolchain.resolve()]
    _run(
        work,
        py,
        "-I",
        "-B",
        PROJECT / "tools/export_service_contract.py",
        "--out",
        output / "rules",
        *flags,
    )


def main() -> None:
    """生成经安装验证的 wheel、系统包、离线规则、启动样本和同批摘要。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True, help="固定 Kernel 交付目录")
    parser.add_argument("--wheelhouse", type=Path, required=True, help="本地 Python 依赖归档目录")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--mei", type=Path)
    parser.add_argument("--toolchain", type=Path)
    args = parser.parse_args()
    if bool(args.mei) != bool(args.toolchain):
        parser.error("下游目录须成对指定")
    dest = args.out.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("输出目录已存在")
    for name in ("PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PYTHONOPTIMIZE"):
        os.environ.pop(name, None)
    os.environ.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", SOURCE_DATE_EPOCH="315532800")
    source = None if args.development else _commit()
    recipe = tomllib.loads((PROJECT / "ghrah/recipe.toml").read_text())["packages"][
        "ghrah-service-manager"
    ]
    kernel, archive = _kernel(args.kernel.resolve(), recipe)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as tmp,
        tempfile.TemporaryDirectory(dir=dest.parent) as stage,
    ):
        work = Path(tmp)
        output = Path(stage) / "artifacts"
        output.mkdir()
        build = work / "build"
        flags = ["--development"] if args.development else []
        _run(work, "mei", "recipe", "build", PROJECT, "--out", build, *flags)
        info = json.loads((build / "build.json").read_bytes())
        (package,) = (build / "archives").glob("*.ghpkg")
        (wheel,) = (build / "stage/lib/service-manager").glob("*.whl")
        if info["target"] != "linux-x86_64" or info["source_mode"] != (
            "commit" if source else "development"
        ):
            raise ValueError("构建目标或来源模式不符")
        with ZipFile(wheel) as zipfile:
            if not any(".dist-info/licenses/" in name for name in zipfile.namelist()):
                raise ValueError("wheel 缺少许可证")
        for path in (package, wheel, build / "build.json"):
            shutil.copyfile(path, output / path.name)
        _verify(work, output, wheel, kernel, args)
        if source and _commit() != source:
            raise ValueError("构建期间管理器提交发生变化")
        receipt = {
            "schema": 1,
            "source": source,
            "source_mode": info["source_mode"],
            "version": recipe["version"],
            "revision": recipe["revision"],
            "target": info["target"],
            "requires": recipe["requires"],
            "kernel_receipt_sha256": _sha(args.kernel / "receipt.json"),
            "kernel_package_sha256": _sha(archive),
            "kernel_wheel_sha256": _sha(kernel),
            "test_lock_sha256": _sha(PROJECT / "tools/test-linux-x86_64.txt"),
            "files": {
                p.relative_to(output).as_posix(): _sha(p)
                for p in sorted(output.rglob("*"))
                if p.is_file()
            },
        }
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        output.rename(dest)


if __name__ == "__main__":
    main()
