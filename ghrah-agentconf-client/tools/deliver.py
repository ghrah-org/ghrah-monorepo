# SPDX-License-Identifier: Apache-2.0
"""按固定的上游制品离线交付模型配置服务和设置界面。"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
WEB = "agentconf-settings-web"
SERVICE = "ghrah-agentconf-client"
TARGET = "linux-x86_64"


def _sha(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _source() -> str:
    if subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=ROOT):
        raise ValueError("正式构建需要干净检出，试构建使用 --development")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def _inputs(args: argparse.Namespace) -> dict:
    pins = json.loads((TOOLS / "inputs.json").read_bytes())
    for component, files in pins.items():
        for name, digest in files.items():
            if _sha(getattr(args, component) / name) != digest:
                raise ValueError(f"上游制品不匹配 {name}")
    for name, digest in pins["observer"].items():
        vendor = ROOT / ("vendor" if name.endswith(".whl") else "web/src/vendor")
        if _sha(vendor / name) != digest:
            raise ValueError(f"本地接口归档不匹配 {name}")
    return pins


def _build(name: str, work: Path, out: Path, source: str | None) -> dict:
    folder = work / name
    project = ROOT if name == SERVICE else ROOT / "web"
    argv = ["mei", "recipe", "build", project, "--out", folder]
    if not source:
        argv.append("--development")
    subprocess.run(argv, cwd=work, check=True)
    log = folder / "build.json"
    info = json.loads(log.read_bytes())
    (file,) = (folder / "archives").glob("*.ghpkg")
    archive = {"file": file.name, "size": file.stat().st_size, "sha256": _sha(file)}
    if (
        info["target"] != TARGET
        or not info["offline"]
        or info["source_mode"] != ("commit" if source else "development")
        or (source and any(item["commit"] != source for item in info["sources"].values()))
        or info["archives"] != {name: archive}
    ):
        raise ValueError(f"{name} 来源或归档回读失败")
    control = folder / "packages" / name / "control"
    meta = json.loads((control / "package.json").read_bytes())
    files = json.loads((control / "files.json").read_bytes())
    if meta["id"] != name or meta["target"] != TARGET or meta["license"] != "Apache-2.0":
        raise ValueError(f"{name} 包身份或许可证错误")
    dependencies = [{"id": "ghrah-kernel", "version": "=0.1.0-alpha.0", "revision": 4}]
    if meta["requires"] != (dependencies if name == SERVICE else []):
        raise ValueError(f"{name} 安装依赖不符")
    for item in files:
        if _sha(folder / "stage" / item["path"]) != item["sha256"]:
            raise ValueError(f"{name} 文件内容不一致")
    shutil.copyfile(file, out / file.name)
    shutil.copyfile(log, out / f"{name}.build.json")
    return {
        **archive,
        **{k: meta[k] for k in ("version", "revision", "license", "requires", "artifacts")},
        "files": files,
    }


def _verify(work: Path, out: Path, args: argparse.Namespace, pins: dict) -> None:
    stage = work / SERVICE / "stage"
    (wheel,) = (stage / "lib/agentconf-client").glob("*.whl")
    (sdk,) = (stage / "lib/observer-client").glob("*.whl")
    if _sha(sdk) != pins["observer"][sdk.name]:
        raise ValueError("制品中的发布客户端不符")
    definition = "services/agentconf-client.toml"
    if _sha(stage / definition) != _sha(ROOT / definition):
        raise ValueError("服务声明不符")
    js = work / WEB / "stage/web/agentconf/connections.js"
    if 'from "/shell/vue.js"' not in js.read_text():
        raise ValueError("设置界面没有使用宿主 Vue")
    with ZipFile(wheel) as archive:
        if not any(".dist-info/licenses/" in f for f in archive.namelist()):
            raise ValueError("wheel 缺许可证")
    shutil.copyfile(wheel, out / wheel.name)
    shutil.copyfile(stage / definition, out / "agentconf-client.toml")
    env = work / "env"
    py = env / "bin/python"

    def run(*command: str | Path) -> None:
        subprocess.run(command, cwd=work, check=True)

    (kernel,) = pins["kernel"]
    run("uv", "venv", "--offline", "--python", sys.executable, env)
    install = ("uv", "pip", "install", "--offline", "--python", py)
    lock = TOOLS / "runtime-linux-x86_64.txt"
    tests = TOOLS / "tests-linux-x86_64.txt"
    run(*install, "--require-hashes", "--no-index", "--find-links", args.wheelhouse, "-r", lock)
    run(*install, "--no-deps", args.kernel / kernel, wheel)
    run("uv", "pip", "check", "--python", py)
    run(py, "-I", "-B", "-c", "import ghrah_agentconf_client.__main__")
    run(*install, "--no-deps", sdk)
    run(*install, "--require-hashes", "--no-deps", "-r", tests)
    run("uv", "pip", "check", "--python", py)
    run(
        py,
        "-I",
        "-B",
        "-m",
        "pytest",
        "-c",
        ROOT / "pyproject.toml",
        "-p",
        "no:cacheprovider",
        ROOT / "tests",
        "-q",
        "-W",
        "error",
    )
    for file in (lock, tests):
        shutil.copyfile(file, out / file.name)


def main() -> None:
    """需要显式指定交付目录，不从工作区搜寻兄弟仓。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kernel", "observer", "wheelhouse", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    dest = args.out.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("请使用新交付目录")
    for key in ("kernel", "observer", "wheelhouse"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    for key in (
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
        "PYTHONOPTIMIZE",
        "PYTHONPATH",
        "NODE_PATH",
    ):
        os.environ.pop(key, None)
    os.environ.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", SOURCE_DATE_EPOCH="315532800")
    source = None if args.development else _source()
    pins = _inputs(args)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as scratch,
        tempfile.TemporaryDirectory(dir=dest.parent) as stage,
    ):
        work = Path(scratch)
        out = Path(stage) / "release"
        out.mkdir()
        packages = {name: _build(name, work, out, source) for name in (SERVICE, WEB)}
        _verify(work, out, args, pins)
        if source and _source() != source:
            raise ValueError("构建期间源码发生变化")
        if source:
            tree = subprocess.check_output(
                ["git", "ls-tree", "-r", source, "--", "."], cwd=ROOT, text=True
            )
            (out / "source-tree.txt").write_text(tree)
        receipt = {
            "schema": 1,
            "source": source,
            "source_mode": "commit" if source else "development",
            "target": TARGET,
            "inputs": pins,
            "packages": packages,
            "files": {p.name: _sha(p) for p in sorted(out.iterdir())},
        }
        (out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        (out / "SHA256SUMS").write_text(
            "".join(f"{_sha(p)}  {p.name}\n" for p in sorted(out.iterdir()))
        )
        out.rename(dest)


if __name__ == "__main__":
    main()
