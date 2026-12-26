# SPDX-License-Identifier: Apache-2.0
"""按固定的上游制品离线交付项目服务、Workspace 能力和项目 Web 包。"""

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

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
WEB = "subject-project-web"
SUBJECT = "ghrah-subject"
TARGET = "linux-x86_64"
WEB_DIGEST = "d577edda0f4b7553c9ec8fc8f66f58ca569b70abf967ef326d5dbe6a65dba420"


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
    for item in [ROOT / "launch-defaults-v1.toml", ROOT / "tests/fixtures/launch-cases-v1.json"]:
        if _sha(item) != pins["manager"]["inputs/" + item.name]:
            raise ValueError(f"管理器输入样本漂移 {item.name}")
    (types,) = (ROOT / "web/src/vendor").glob("*.tgz")
    if _sha(types) != pins["observer"][types.name]:
        raise ValueError("Web 宿主类型归档不匹配")
    return pins


def _build(name: str, work: Path, out: Path, source: str | None) -> dict:
    folder = work / name
    project = ROOT if name == SUBJECT else ROOT / "web"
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
    if name == SUBJECT and meta["requires"] != [
        {"id": "ghrah-core", "version": "=0.3.0-alpha.0", "revision": 5},
        {"id": "ghrah-kernel", "version": "=0.1.0-alpha.0", "revision": 4},
    ]:
        raise ValueError("运行依赖偏离已验收的 Core、Kernel 组合")
    if name == WEB and archive["sha256"] != WEB_DIGEST:
        raise ValueError("项目 Web 字节与已发行修订 4 不一致")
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
    stage = work / SUBJECT / "stage"
    (wheel,) = (stage / "lib/subject").glob("*.whl")
    definition = tomllib.loads((stage / "services/subject.toml").read_text())
    if (
        definition["config"] != {"defaults_artifact": "launch-defaults"}
        or definition["entry"]["loader"]["options"]["module"] != "ghrah_subject"
    ):
        raise ValueError("Subject 启动入口不一致")
    for service in (ROOT / "services").glob("*.toml"):
        if _sha(stage / "services" / service.name) != _sha(service):
            raise ValueError(f"服务定义不一致 {service.name}")
    if _sha(stage / "config/launch-defaults-v1.toml") != _sha(ROOT / "launch-defaults-v1.toml"):
        raise ValueError("启动输入声明不一致")
    with ZipFile(wheel) as archive:
        if not any(".dist-info/licenses/" in f for f in archive.namelist()):
            raise ValueError("wheel 缺许可证")
        root = stage / "abilities/workspace"
        for asset in root.rglob("*"):
            if asset.is_file() and asset.read_bytes() != archive.read(
                "ghrah_subject/ability_packages/" + asset.relative_to(root).as_posix()
            ):
                raise ValueError(f"能力导出不一致 {asset.name}")
    shutil.copyfile(wheel, out / wheel.name)
    env = work / "env"
    py = env / "bin/python"

    def run(*command: str | Path) -> None:
        subprocess.run(command, cwd=work, check=True)

    def upstream(key: str) -> Path:
        (name,) = [n for n in pins[key] if n.endswith(".whl")]
        return getattr(args, key) / name

    run("uv", "venv", "--offline", "--python", sys.executable, env)
    install = ("uv", "pip", "install", "--offline", "--no-index", "--python", py)
    lock = TOOLS / "runtime-linux-x86_64.txt"
    run(*install, "--require-hashes", "--find-links", args.wheelhouse, "-r", lock)
    run(*install, "--no-deps", upstream("kernel"), upstream("core"), wheel)
    run("uv", "pip", "check", "--python", py)
    test = (py, "-I", "-B", TOOLS / "check_installed.py")
    run(
        *test,
        args.core / "python-api-v1.json",
        ROOT / "tests/fixtures/launch-cases-v1.json",
        out / "core-imports.json",
    )
    run(*install, "--no-deps", upstream("observer"))
    run("uv", "pip", "check", "--python", py)
    run(*test)
    shutil.copyfile(lock, out / lock.name)


def main() -> None:
    """需要显式指定交付目录，不从工作区搜寻兄弟仓。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("kernel", "manager", "core", "observer", "wheelhouse", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--development", action="store_true")
    args = parser.parse_args()
    dest = args.out.absolute()
    if dest.exists() or dest.is_symlink():
        parser.error("请使用新交付目录")
    for key in ("kernel", "manager", "core", "observer", "wheelhouse"):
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
        packages = {name: _build(name, work, out, source) for name in (SUBJECT, WEB)}
        _verify(work, out, args, pins)
        if source and _source() != source:
            raise ValueError("构建期间源码发生变化")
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
