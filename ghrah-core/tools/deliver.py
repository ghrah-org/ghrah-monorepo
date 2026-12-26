# SPDX-License-Identifier: Apache-2.0
"""从独立工程离线构建 Core，可选构建能力界面。交付前在隔离环境验收 wheel。"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from email import message_from_bytes
from pathlib import Path
from zipfile import ZipFile

PROJECT = Path(__file__).resolve().parents[1]
KERNEL_WHEEL = "9628b9aea036ff04466b5d7e570f5010c34e4f027d7330e28f3691cc515af4d3"
WEB_RELEASE = "b9417a4d8cb079624a531a8c52f360b97201be22988e68882cfd3cb059aac5db"


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _run(cwd: Path, *args: str | Path) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def _commit() -> str:
    if subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=PROJECT):
        raise ValueError("正式构建要求干净的 Core 检出，试构建请用 --development")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True).strip()


def _build(project: Path, work: Path, output: Path, development: bool) -> dict:
    folder = work / project.name
    flags = ["--development"] if development else []
    _run(work, "mei", "recipe", "build", project, "--out", folder, *flags)
    info = json.loads((folder / "build.json").read_bytes())
    if info["target"] != "linux-x86_64" or info["source_mode"] != (
        "development" if development else "commit"
    ):
        raise ValueError("构建来源或目标不符")
    (archive,) = (folder / "archives").glob("*.ghpkg")
    recipe = tomllib.loads((project / "ghrah/recipe.toml").read_text(encoding="utf-8"))
    ((name, package),) = recipe["packages"].items()
    if (
        name == "core-ability-web"
        and (package["version"], package["revision"]) == ("0.3.0-alpha.0", 3)
        and _sha(archive) != WEB_RELEASE
    ):
        raise ValueError("已发布的能力 Web 修订与本次构建内容不一致")
    shutil.copyfile(archive, output / archive.name)
    shutil.copyfile(folder / "build.json", output / f"{name}.build.json")
    return {name: {k: package[k] for k in ("version", "revision", "requires") if k in package}}


def _verify(wheel: Path, kernel: Path, wheelhouse: Path, work: Path, output: Path) -> dict:
    tools = PROJECT / "tools"
    run_lock = tools / "runtime-linux-x86_64.txt"
    test_lock = tools / "test-linux-x86_64.txt"
    definition = PROJECT / "core-abilities.toml"
    with ZipFile(wheel) as archive:
        (metadata,) = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        meta = message_from_bytes(archive.read(metadata))
        dependencies = meta.get_all("Requires-Dist", [])
        if (
            meta["Name"] != "ghrah-core"
            or not any(".dist-info/licenses/" in n for n in archive.namelist())
            or "ghrah-kernel==0.1.0a0" not in dependencies
            or any("@" in dep or "workspace:" in dep or "observer" in dep for dep in dependencies)
        ):
            raise ValueError("Core wheel 声明、许可证或依赖不符合独立交付要求")
        if archive.read("ghrah/core-abilities.toml") != definition.read_bytes():
            raise ValueError("wheel 与服务定义不一致")
        for name in ("python-api-v1.json", "python-cases-v1.json"):
            (output / name).write_bytes(archive.read("ghrah/contracts/" + name))
    contract = json.loads((output / "python-api-v1.json").read_bytes())
    if contract["version"] != meta["Version"]:
        raise ValueError("消费契约与 wheel 版本不一致")
    shutil.copyfile(definition, output / definition.name)
    shutil.copyfile(wheel, output / wheel.name)
    env = work / "env"
    py = env / "bin/python"
    _run(work, "uv", "venv", "--offline", "--python", sys.executable, env)
    install = ("uv", "pip", "install", "--offline", "--python", py)
    locked = (*install, "--require-hashes", "--find-links", wheelhouse, "-r")
    _run(work, *locked, run_lock)
    _run(work, *install, "--no-deps", kernel, wheel)
    _run(work, "uv", "pip", "check", "--python", py)
    _run(
        work,
        py,
        "-I",
        "-B",
        "-c",
        "import sys; from importlib.util import find_spec; "
        "from ghrah.project_runtime.core_management import SCHEMES; "
        "assert SCHEMES and not any(find_spec(k) for k in "
        "('ghrah_subject','ghrah_service_manager','ghrah_observer_backend','pytest')); "
        "assert not any(k.startswith('ghrah_observer') for k in sys.modules)",
    )
    _run(work, *locked, run_lock, "-r", test_lock)
    _run(work, "uv", "pip", "check", "--python", py)
    suite = work / "suite"
    suite.mkdir()
    for name in ("tests", "protocol", "tools"):
        shutil.copytree(
            PROJECT / name,
            suite / name,
            ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
        )
    for name in ("core-abilities.toml", "core-management.toml", "pyproject.toml"):
        shutil.copyfile(PROJECT / name, suite / name)
    # 静态分层用例按原目录布局检查实际安装的文件。解释器只从环境加载模块。
    installed = env / "lib/python3.15/site-packages/ghrah"
    shutil.copytree(installed, suite / "src/ghrah")
    _run(suite, py, "-I", "-B", "-m", "pytest", "-q", "-W", "error", "--tb=short", "tests")
    return {
        "wheel_version": meta["Version"],
        "dependencies": dependencies,
        "runtime_lock_sha256": _sha(run_lock),
        "test_lock_sha256": _sha(test_lock),
        "database_schema": contract["database_schema"],
    }


def main() -> None:
    """仅在所选包与独立安装均通过后公布制品和来源摘要。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel-wheel", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--with-web", action="store_true")
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    dest = args.out.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("输出目录已存在")
    kernel = args.kernel_wheel.resolve(strict=True)
    if _sha(kernel) != KERNEL_WHEEL:
        parser.error("Kernel wheel 与已验收版本不匹配")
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
        tempfile.TemporaryDirectory() as tmp,
        tempfile.TemporaryDirectory(dir=dest.parent) as stage,
    ):
        work = Path(tmp)
        output = Path(stage) / "release"
        output.mkdir()
        packages = _build(PROJECT, work, output, args.development)
        core = work / PROJECT.name / "stage"
        (wheel,) = (core / "lib/core").glob("*.whl")
        if (core / "services/core-abilities.toml").read_bytes() != (
            PROJECT / "core-abilities.toml"
        ).read_bytes():
            raise ValueError("系统包的能力服务定义不匹配")
        receipt = {
            "schema": 1,
            "source": source,
            "target": "linux-x86_64",
            "source_mode": "development" if args.development else "commit",
            "kernel_wheel_sha256": KERNEL_WHEEL,
            "packages": packages,
        }
        if args.with_web:
            web = PROJECT / "web"
            packages.update(_build(web, work, output, args.development))
            receipt["host_types_sha256"] = _sha(web / "src/vendor/observer-host-v1.tgz")
            receipt["pnpm_lock_sha256"] = _sha(web / "pnpm-lock.yaml")
            receipt["ability_js_sha256"] = _sha(work / "web/stage/web/core/ability.js")
        receipt.update(_verify(wheel, kernel, args.wheelhouse.resolve(), work, output))
        if source and _commit() != source:
            raise ValueError("构建期间源码发生变化")
        receipt["files"] = {p.name: _sha(p) for p in sorted(output.iterdir())}
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        output.rename(dest)


if __name__ == "__main__":
    main()
