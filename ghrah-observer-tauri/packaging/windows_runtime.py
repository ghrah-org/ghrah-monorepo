# SPDX-License-Identifier: Apache-2.0
"""在 Windows 发布机上核验原生装配目录，并备齐安装器需要的离线文件。"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from ghrah_toolchain.package_release import check_requirements, verify_release_inputs
from mei.native_artifact import target_parts
from mei.package_runtime import verify_packages


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check_tree(root: Path) -> None:
    for p in root.rglob("*"):
        if p.is_symlink() or p.is_junction() or not (p.is_file() or p.is_dir()):
            raise ValueError(f"只允许普通文件和目录 {p}")


def _copy_python(root: Path) -> Path:
    version = platform.python_version()
    prefix = Path(sys.base_prefix).resolve(strict=True)
    if prefix.name != f"cpython-{version}-windows-x86_64-none":
        raise ValueError("请使用 uv 管理的 Windows x64 CPython")
    dest = root / "python" / prefix.name
    dest.mkdir(parents=True)
    for name in ("DLLs", "Lib"):
        _check_tree(prefix / name)
        shutil.copytree(
            prefix / name,
            dest / name,
            ignore=shutil.ignore_patterns("__pycache__", "site-packages", "*.pyc"),
        )
    for name in (
        "python.exe",
        "pythonw.exe",
        "LICENSE.txt",
        "python3.dll",
        "python315.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
    ):
        shutil.copyfile(prefix / name, dest / name)
    return dest / "python.exe"


def _bootstrap(args: argparse.Namespace, root: Path) -> None:
    tools = args.tools
    receipt = json.loads((tools / "toolchain.json").read_bytes())
    req = tools / "requirements.txt"
    if (
        receipt["python"] != platform.python_version()
        or _sha(req) != receipt["requirements_sha256"]
    ):
        raise ValueError("工具链依赖或 Python 版本不符")
    wheels = []
    for item in (receipt, receipt["mei"]):
        wheel = tools / item["wheel"]
        if wheel.parent != tools or wheel.suffix != ".whl" or _sha(wheel) != item["wheel_sha256"]:
            raise ValueError("工具链 wheel 与回执不符")
        wheels.append(wheel)
    python = _copy_python(root)
    uv = root / "bin/uv.exe"
    uv.parent.mkdir()
    shutil.copyfile(args.uv, uv)
    version = subprocess.check_output([uv, "--version"], text=True).strip()
    if "x86_64-pc-windows" not in version:
        raise ValueError("需要 Windows x64 uv")
    receipt["uv"] = version
    receipt["uv_sha256"] = _sha(uv)
    (root / "toolchain.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    site = python.parent / "Lib/site-packages"
    cmd = [
        uv,
        "pip",
        "install",
        "--offline",
        "--no-index",
        "--no-config",
        "--no-cache",
        "--link-mode",
        "copy",
        "--no-deps",
        "--target",
        site,
        "--python",
        python,
    ]
    subprocess.run(
        [*cmd, "--find-links", args.tool_wheels, "--require-hashes", "-r", req], check=True
    )
    subprocess.run([*cmd, *wheels], check=True)
    for path in site.glob("*.dist-info/direct_url.json"):
        path.unlink()
    shutil.rmtree(site / "Scripts", ignore_errors=True)
    shutil.rmtree(site / "bin", ignore_errors=True)
    subprocess.run([uv, "pip", "check", "--offline", "--no-config", "--python", python], check=True)
    subprocess.run(
        [
            python,
            "-I",
            "-B",
            "-c",
            "import json; from mei.package_runtime import verify_packages; "
            "from pathlib import Path; r=Path('release'); "
            "verify_packages(r,json.loads((r/'runtime-plan.json').read_bytes()))",
        ],
        cwd=root,
        check=True,
    )
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--offline",
            "--no-config",
            "--no-cache",
            "--no-index",
            "--dry-run",
            "--no-deps",
            "--find-links",
            root / "wheels",
            "--target",
            root / "check",
            "--python",
            python,
            "-r",
            root / "release/runtime-requirements.txt",
        ],
        check=True,
    )


def main() -> None:
    """从经核验的目标发行版生成可传回打包机的运行时归档。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("release", "tools", "wheels", "tool-wheels", "uv", "out"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    args = parser.parse_args()
    source = args.release
    plan = json.loads((source / "runtime-plan.json").read_bytes())
    if (
        os.name != "nt"
        or target_parts(plan["target"]) != ("windows", "x86_64")
        or plan["id"] != "ghrah"
        or plan["schema"] != 3
        or "observer" not in plan["boot"]
        or plan["system"]["python"] != platform.python_version()
    ):
        raise ValueError("需要本机 Windows x64 的 ghrah 发行版")
    _check_tree(source)
    verify_release_inputs(source, plan)
    verify_packages(source, plan)
    check_requirements((source / "runtime-requirements.txt").read_bytes(), plan["wheels"])
    args.out.mkdir()
    root = args.out.resolve() / "runtime"
    shutil.copytree(source, root / "release")
    (root / "wheels").mkdir()
    for wheel in args.wheels.glob("*.whl"):
        shutil.copyfile(wheel, root / "wheels" / wheel.name)
    _bootstrap(args, root)
    shutil.rmtree(root / "check", ignore_errors=True)
    files = {
        p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()
    }
    (root / "runtime.json").write_text(
        json.dumps({"schema": 1, "platform": "windows-x86_64", "files": files}, indent=2),
        encoding="utf-8",
    )
    archive = args.out / "runtime.zip"
    with ZipFile(archive, "x", compression=ZIP_DEFLATED) as output:
        for path in [*files, "runtime.json"]:
            output.write(root / path, path)
    print(_sha(archive), archive)


if __name__ == "__main__":
    main()
