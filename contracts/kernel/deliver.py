# SPDX-License-Identifier: Apache-2.0
"""从独立工程构建和验收 Kernel、SDK 与协议样本，生成本地交付回执。"""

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

VECTORS = "kernel-vectors-v1.json"
# 同版本同修订只接收与既有发行版完全相同的归档。
PUBLISHED = {
    (
        "0.1.0-alpha.0",
        4,
        "linux-x86_64",
    ): "553137f71d0c9d0a40aea1676e784151f4015ae0f374b60f9db5c3ae97221427",
}


def digest(file: Path) -> str:
    """计算单个交付文件的 SHA-256。"""
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(cwd: Path, *args: str | Path) -> None:
    """在明确指定的目录执行一个验收步骤。"""
    subprocess.run(args, cwd=cwd, check=True)


def commit(project: Path) -> str:
    """正式回执仅记录干净的工程提交。"""
    if subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=project):
        raise ValueError(f"{project.name} 含未提交的改动，开发快照请用 --development")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=project, text=True).strip()


def copy_inputs(source: Path, dest: Path, names: list[str]) -> None:
    """只复制组件自身所需的源码和测试，排除工作区依赖和旧产物。"""
    dest.mkdir()
    for name in names:
        path = source / name
        if path.is_file():
            shutil.copyfile(path, dest / name)
        else:
            shutil.copytree(
                path,
                dest / name,
                ignore=shutil.ignore_patterns(
                    "__pycache__", "*.pyc", "node_modules", "mechanism-e1-interop.json"
                ),
            )


def python_sdk(project: Path, work: Path, output: Path, development: bool) -> dict:
    """用 mei 的隔离构建产出系统包，再从 wheel 验收命名服务和 SDK。"""
    staging = work / "pack"
    flags = ["--development"] if development else []
    run(work, "mei", "recipe", "build", project, "--out", staging, *flags)
    build = json.loads((staging / "build.json").read_bytes())
    spec = tomllib.loads((project / "ghrah/recipe.toml").read_text())["packages"]["ghrah-kernel"]
    pyproject = tomllib.loads((project / "pyproject.toml").read_text())["project"]
    identity = (spec["version"], spec["revision"], build["target"])
    (archive,) = (staging / "archives").glob("*.ghpkg")
    if identity in PUBLISHED and digest(archive) != PUBLISHED[identity]:
        raise ValueError("已发行的 Kernel 同一修订出现不同字节")
    (wheel,) = (staging / "stage/lib/kernel").glob("*.whl")
    with ZipFile(wheel) as package:
        if not any(".dist-info/licenses/" in name for name in package.namelist()):
            raise ValueError("wheel 缺少许可证")
    for file in (archive, wheel, staging / "build.json", staging / "stage/services/names.toml"):
        shutil.copyfile(file, output / file.name)

    # 测试目录不含 src 或原夹具。-I 还会阻止开发环境的可编辑安装进入解释器。
    suite = work / "check-python"
    copy_inputs(project, suite, ["tests", "pyproject.toml"])
    env = work / "venv"
    py = env / "bin/python"
    deps = project / "tools/test-linux-x86_64.txt"
    run(work, "uv", "venv", "--offline", "--python", sys.executable, env)
    run(work, "uv", "pip", "sync", "--offline", "--python", py, "--require-hashes", deps)
    run(work, "uv", "pip", "install", "--offline", "--python", py, "--no-deps", wheel)
    run(work, "uv", "pip", "check", "--python", py)
    consumer = work / "consumer/consumer.mjs"
    run(
        suite, py, "-I", "-B", "tests/verify_install.py", *([consumer] if consumer.exists() else [])
    )
    tests = [
        "test_node_wire_contract",
        "test_shared_mapping_contract",
        "test_rpc_payload_contract",
        "test_rpc_requests",
        "test_rpc_results",
    ]
    run(
        suite,
        py,
        "-I",
        "-B",
        "-m",
        "pytest",
        "-q",
        "-W",
        "error",
        *(f"tests/{name}.py" for name in tests),
    )
    return {
        "target": build["target"],
        "version": spec["version"],
        "revision": spec["revision"],
        "python_sdk": pyproject["version"],
        "python": build["tools"]["python3.15"]["version"],
        "test_lock_sha256": digest(deps),
        "build_mode": build["source_mode"],
    }


def node_sdk(project: Path, work: Path, output: Path) -> dict:
    """从冻结的 pnpm 依赖构建，在独立消费工程安装 tgz 并核对类型和运行接口。"""
    sdk = work / "node"
    copy_inputs(project, sdk, ["src", "test", "tools", "package.json", "pnpm-lock.yaml", "LICENSE"])
    run(sdk, "pnpm", "install", "--offline", "--frozen-lockfile", "--ignore-scripts")
    run(sdk, "pnpm", "test")
    run(sdk, "pnpm", "pack", "--pack-destination", output)
    (archive,) = output.glob("*.tgz")
    consumer = work / "consumer"
    copy_inputs(sdk / "tools", consumer, ["consumer.mts", "consumer.mjs"])
    (consumer / "package.json").write_text('{"private":true,"type":"module"}\n')
    run(consumer, "pnpm", "add", "--offline", "--ignore-scripts", archive, "typescript@5.9.3")
    run(consumer, "node", "consumer.mjs")
    run(
        consumer,
        "pnpm",
        "exec",
        "tsc",
        "--strict",
        "--noEmit",
        "--module",
        "NodeNext",
        "--target",
        "ES2023",
        "consumer.mts",
    )
    installed = consumer / "node_modules/@ghrah/kernel-node"
    for name in [
        "LICENSE",
        "src/index.d.mts",
        *(str(p.relative_to(sdk)) for p in (sdk / "src").glob("*.mjs")),
    ]:
        if digest(sdk / name) != digest(installed / name):
            raise ValueError(f"安装后的 Node SDK 不匹配 {name}")
    return {
        "version": json.loads((sdk / "package.json").read_bytes())["version"],
        "lock_sha256": digest(sdk / "pnpm-lock.yaml"),
        "node": subprocess.check_output(["node", "--version"], text=True).strip(),
        "pnpm": subprocess.check_output(["pnpm", "--version"], cwd=sdk, text=True).strip(),
    }


def main() -> None:
    """仅在选定的工程全部通过验收后公布文件及其摘要。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, help="Python 工程目录")
    parser.add_argument("--node", type=Path, help="Node 工程目录")
    parser.add_argument("--vectors", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--development", action="store_true", help="允许未提交的开发快照")
    args = parser.parse_args()
    if not __debug__:
        parser.error("验收必须开启断言")
    if not (args.python or args.node):
        parser.error("至少选择一套 SDK")
    out = args.out.absolute()
    if out.exists() or out.is_symlink():
        parser.error("请指定尚不存在的输出目录")
    out.parent.mkdir(parents=True, exist_ok=True)
    for key in ("PYTHONPATH", "VIRTUAL_ENV", "NODE_PATH", "UV_PROJECT_ENVIRONMENT"):
        os.environ.pop(key, None)
    os.environ.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", SOURCE_DATE_EPOCH="315532800")
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=out.parent) as stage:
        work = Path(tmp)
        output = Path(stage) / "artifacts"
        output.mkdir()
        shutil.copyfile(args.vectors, output / VECTORS)
        os.environ["GHRAH_KERNEL_VECTORS"] = str(output / VECTORS)
        receipt = {
            "schema": 1,
            "profile": "mechanism-e1",
            "vectors": 1,
            "driver_sha256": digest(Path(__file__)),
            "source_mode": "development" if args.development else "commit",
        }
        projects = {
            name: path for name, path in (("python", args.python), ("node", args.node)) if path
        }
        if not args.development:
            receipt["sources"] = {name: commit(path) for name, path in projects.items()}
        if args.node:
            receipt["node"] = node_sdk(args.node.resolve(), work, output)
        if args.python:
            receipt["kernel"] = python_sdk(args.python.resolve(), work, output, args.development)
        if not args.development:
            for name, path in projects.items():
                if commit(path) != receipt["sources"][name]:
                    raise ValueError("交付期间源码提交发生变化")
        if args.python and args.node:
            receipt["node_names_inspect"] = True
        receipt["files"] = {p.name: digest(p) for p in sorted(output.iterdir())}
        (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        output.rename(out)


if __name__ == "__main__":
    main()
