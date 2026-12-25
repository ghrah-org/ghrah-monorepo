# SPDX-License-Identifier: Apache-2.0
"""将独立构建的桌面程序和 ghrah 发行目录组合为用户级 Linux 安装包。"""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parent


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _host(source: Path, root: Path) -> None:
    receipt = json.loads((source / "host.json").read_bytes())
    files = {"ghrah-observer-tauri", "index.html", "icon.png"}
    if (
        receipt["schema"] != 1
        or receipt["target"] != "tauri"
        or receipt["host"] != "ghrah-observer-tauri"
        or receipt["entry"] != "/desktop"
        or receipt["platform"] != "linux-x86_64"
        or set(receipt["files"]) != files
    ):
        raise ValueError("宿主回执与目标不匹配")
    for name in files | {"host.json"}:
        path = source / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"宿主输入须为普通文件 {name}")
        shutil.copy2(path, root / name)
        if name in files and _digest(root / name) != receipt["files"][name]:
            raise ValueError(f"宿主文件摘要不符 {name}")


def _release(source: Path, root: Path) -> None:
    required = {
        "packages.toml",
        "distribution-lock.json",
        "distribution-inputs.json",
        "runtime-plan.json",
        "runtime-requirements.txt",
        "packages",
    }
    if {p.name for p in source.iterdir()} != required or any(
        p.is_symlink() or not (p.is_file() or p.is_dir()) for p in source.rglob("*")
    ):
        raise ValueError("需要独立的包管理发行目录，不能混入链接或额外输入")
    plan = json.loads((source / "runtime-plan.json").read_bytes())
    if (
        plan["kind"] != "runtime-plan"
        or plan["schema"] != 3
        or plan["id"] != "ghrah"
        or plan["target"] != "linux-x86_64"
        or "observer" not in plan["boot"]
        or plan["system"]["python"] != platform.python_version()
    ):
        raise ValueError("需要与构建解释器一致且启用 Observer 的 Linux x86_64 ghrah 发行版")
    shutil.copytree(source, root / "release")


def _bootstrap(root: Path, tools: Path, uv: Path) -> None:
    receipt = json.loads((tools / "toolchain.json").read_bytes())
    version = platform.python_version()
    prefix = Path(sys.base_prefix)
    if (
        prefix.name != f"cpython-{version}-linux-x86_64-gnu"
        or receipt["python"] != version
        or subprocess.check_output([uv, "--version"], text=True).strip() != receipt["uv"]
    ):
        raise ValueError("需要与工具链回执匹配的 uv 及独立 CPython")
    requirements = tools / "requirements.txt"
    if _digest(requirements) != receipt["requirements_sha256"]:
        raise ValueError("工具链依赖锁与回执不符")
    wheels = []
    for item in (receipt, receipt["mei"]):
        name = item["wheel"]
        wheel = tools / name
        if (
            Path(name).name != name
            or not name.endswith(".whl")
            or wheel.is_symlink()
            or _digest(wheel) != item["wheel_sha256"]
        ):
            raise ValueError("工具链 wheel 与回执不符")
        wheels.append(wheel)
    target = root / "python" / prefix.name
    shutil.copytree(
        prefix, target, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", "site-packages")
    )
    site = (
        target
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    )
    (root / "bin").mkdir()
    python = root / "bin/python"
    python.symlink_to(f"../python/{prefix.name}/bin/python3")
    shutil.copy2(uv, root / "bin/uv")
    shutil.copy2(tools / "toolchain.json", root)
    # 发布机仅从离线缓存按锁取工具依赖。运行机器使用已经安装好的独立解释器。
    command = [
        uv,
        "pip",
        "install",
        "--offline",
        "--no-config",
        "--no-deps",
        "--link-mode",
        "copy",
        "--target",
        site,
        "--python",
        python,
    ]
    subprocess.run([*command, "--require-hashes", "-r", requirements], check=True)
    subprocess.run([*command, "--no-index", *wheels], check=True)
    shutil.rmtree(site / "bin", ignore_errors=True)
    for path in site.glob("*.dist-info/direct_url.json"):
        path.unlink()
    subprocess.run([uv, "pip", "check", "--offline", "--no-config", "--python", python], check=True)
    subprocess.run(
        [
            python,
            "-I",
            "-B",
            "-c",
            """
import json
from pathlib import Path
from ghrah_toolchain.package_release import check_requirements, verify_release_inputs
from mei.package_runtime import verify_packages
root = Path("release")
plan = json.loads((root / "runtime-plan.json").read_bytes())
verify_release_inputs(root, plan)
verify_packages(root, plan)
check_requirements((root / "runtime-requirements.txt").read_bytes(), plan["wheels"])
""",
        ],
        cwd=root,
        check=True,
    )


def _offline(root: Path, source: Path) -> None:
    wheels = root / "wheels"
    wheels.mkdir()
    for path in source.glob("*.whl"):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"离线依赖必须是普通文件 {path}")
        shutil.copy2(path, wheels)
    subprocess.run(
        [
            root / "bin/uv",
            "pip",
            "install",
            "--offline",
            "--no-config",
            "--no-index",
            "--no-cache",
            "--dry-run",
            "--no-deps",
            "--find-links",
            wheels,
            "--python",
            root / "bin/python",
            "--target",
            root / "check",
            "-r",
            root / "release/runtime-requirements.txt",
        ],
        check=True,
        cwd=root,
    )

    shutil.rmtree(root / "check", ignore_errors=True)


def _webkit(usr: Path, root: Path) -> None:
    """可选的 Arch WebKitGTK 只读库视图，输入为已验证系统包解出的 usr。"""
    dest = root / "webkit"
    dest.mkdir()
    for pat in (
        "libwebkit2gtk-4.1.so*",
        "libjavascriptcoregtk-4.1.so*",
        "libmanette*",
        "libwoff2*",
    ):
        sources = list((usr / "lib").glob(pat))
        if not sources:
            raise ValueError(f"缺少 {pat}")
        for path in sources:
            shutil.copy2(path, dest / path.name, follow_symlinks=False)
    shutil.copytree(usr / "lib/webkit2gtk-4.1", dest / "webkit2gtk-4.1")
    for name in ("webkit2gtk-4.1", "woff2"):
        shutil.copytree(usr / "share/licenses" / name, root / "licenses" / name)


def _installer(root: Path, output: Path) -> None:
    archive = root.parent / "payload.tar.gz"
    subprocess.run(["tar", "-czf", archive, "-C", root, "."], check=True)
    header = (HERE / "install.sh").read_text(encoding="utf-8")
    offset = header.count("\n") + 1
    header = header.replace("@SHA256@", _digest(archive)).replace("@OFFSET@", str(offset))
    ready = root.parent / "installer.run"
    with ready.open("wb") as dest, archive.open("rb") as source:
        dest.write(header.encode())
        shutil.copyfileobj(source, dest)
    ready.chmod(0o755)
    ready.replace(output)
    output.with_suffix(".run.sha256").write_text(f"{_digest(output)}  {output.name}\n")


def main() -> None:
    """在导出工具的临时目录生成免安装目录、安装器和回执。"""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("release", "host", "tools", "wheels", "uv", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--arch-usr", type=Path)
    args = parser.parse_args()
    if platform.machine() != "x86_64" or sys.platform != "linux":
        parser.error("仅支持 Linux x86_64")
    args.out.mkdir()
    root = args.out / "portable"
    root.mkdir()
    _host(args.host, root)
    _release(args.release, root)
    _bootstrap(root, args.tools, args.uv)
    _offline(root, args.wheels)
    if args.arch_usr:
        _webkit(args.arch_usr, root)
    for name in ("ghrah-desktop", "runtime.py", "register.py"):
        shutil.copy2(HERE / name, root)
    shutil.copy2(APP.parent / "LICENSE", root)
    files = {
        str(p.relative_to(root)): _digest(p)
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }
    receipt = {
        "schema": 1,
        "platform": "linux-x86_64",
        "python": platform.python_version(),
        "uv": json.loads((root / "toolchain.json").read_bytes())["uv"],
        "files": files,
        "links": {
            str(p.relative_to(root)): str(p.readlink())
            for p in sorted(root.rglob("*"))
            if p.is_symlink()
        },
    }
    (root / "bundle.json").write_text(json.dumps(receipt, indent=2) + "\n")
    installer = args.out / "ghrah-desktop.run"
    _installer(root, installer)
    (args.out / "payload.tar.gz").unlink()
    result = {
        name: _digest(root / name)
        for name in (
            "host.json",
            "toolchain.json",
            "bundle.json",
            "release/runtime-plan.json",
            "release/runtime-requirements.txt",
            "bin/uv",
            "bin/python",
        )
    }
    result[installer.name] = _digest(installer)
    (args.out / "checksums.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
