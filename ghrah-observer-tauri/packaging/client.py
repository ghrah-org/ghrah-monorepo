# SPDX-License-Identifier: Apache-2.0
"""打包独立桌面客户端或附带原生 ghrah 发行版的 Windows 安装器。"""

import argparse
import hashlib
import json
import ntpath
import plistlib
import shutil
import subprocess
import tomllib
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile

APP = Path(__file__).resolve().parents[1]
HOST = "ghrah-observer-tauri"
WINDOWS = "x86_64-pc-windows-gnu"
MAC = ("aarch64-apple-darwin", "x86_64-apple-darwin")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build(triples: tuple[str, ...], bundled: bool = False) -> list[Path]:
    command = ["cargo", "build", "--release", "--offline", "--locked", "--target-dir", "target"]
    if bundled:
        command.extend(["--features", "windows-bundle"])
    for triple in triples:
        command.extend(["--target", triple])
    subprocess.run(command, cwd=APP, check=True)
    return [APP / "target" / triple / "release" for triple in triples]


def _runtime(source: Path, out: Path) -> dict:
    root = out / "runtime"
    with ZipFile(source) as archive:
        meta = json.loads(archive.read("runtime.json"))
        files = meta["files"]
        entries = archive.namelist()
        if (
            meta["schema"] != 1
            or meta["platform"] != "windows-x86_64"
            or len(set(p.casefold() for p in entries)) != len(entries)
            or set(entries) != set(files) | {"runtime.json"}
            or "runtime.json" in files
        ):
            raise ValueError("运行时归档与清单不符")
        for path in entries:
            # 路径同时用于 Windows 文件系统和卸载脚本，不允许指令和路径别名。
            parts = PurePosixPath(path).parts
            if (
                not parts
                or "/".join(parts) != path
                or any(c in path for c in '\\:"$*?<>|\r\n\0')
                or any(p == ".." or ntpath.isreserved(p) for p in parts)
                or parts[0]
                not in {"bin", "python", "release", "wheels", "runtime.json", "toolchain.json"}
            ):
                raise ValueError(f"非法运行时路径 {path}")
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(path) as src, dest.open("xb") as output:
                shutil.copyfileobj(src, output)
            if path in files and _sha(dest) != files[path]:
                raise ValueError(f"运行时文件摘要不符 {path}")
    plan = json.loads((root / "release/runtime-plan.json").read_bytes())
    required = {
        "bin/uv.exe",
        "python/cpython-3.15.2-windows-x86_64-none/python.exe",
        "toolchain.json",
        "release/packages.toml",
        "release/distribution-lock.json",
        "release/distribution-inputs.json",
        "release/runtime-requirements.txt",
    }
    if (
        not required <= files.keys()
        or plan["kind"] != "runtime-plan"
        or plan["schema"] != 3
        or plan["target"] not in ("windows-amd64", "windows-x86_64")
        or plan["id"] != "ghrah"
        or plan["system"]["python"] != "3.15.2"
        or "observer" not in plan["boot"]
        or not plan["packages"]
        or not any(p.startswith("wheels/") for p in files)
    ):
        raise ValueError("须提供包含 Observer 的 Windows x64 ghrah 发行版")
    shutil.copyfile(APP / "packaging/runtime.py", root / "runtime.py")
    shutil.copyfile(APP.parent / "LICENSE", root / "LICENSE")
    with (out / "remove-runtime.nsh").open("w", encoding="utf-8") as script:
        # 安装代的解释器可能在标准库旁写入缓存。仅移除与随包源码同名的字节码。
        caches = set()
        for module in sorted((root / "python").rglob("*.py")):
            parent = module.parent.relative_to(out).as_posix().replace("/", "\\")
            cache = parent + "\\__pycache__"
            print(f'Delete "$INSTDIR\\{cache}\\{module.stem}.cpython-315.pyc"', file=script)
            caches.add(cache)
        for cache in sorted(caches):
            print(f'RMDir "$INSTDIR\\{cache}"', file=script)
        for path in sorted(root.rglob("*"), reverse=True):
            relative = path.relative_to(out).as_posix().replace("/", "\\")
            action = "RMDir" if path.is_dir() else "Delete"
            print(f'{action} "$INSTDIR\\{relative}"', file=script)
        print(r'RMDir "$INSTDIR\runtime"', file=script)
    return {
        "id": plan["id"],
        "version": plan["version"],
        "plan_sha256": files["release/runtime-plan.json"],
        "archive_sha256": _sha(source),
        "members": sorted(plan["packages"]),
        "boot": plan["boot"],
    }


def _windows(out: Path, receipt: dict, runtime: Path | None = None) -> Path:
    (release,) = _build((WINDOWS,), runtime is not None)
    for name in (HOST + ".exe", "WebView2Loader.dll"):
        shutil.copy2(release / name, out)
    shutil.copy2(APP / "startup/index.html", out)
    shutil.copy2(APP / "src-tauri/icons/icon.png", out)
    receipt["files"] = {f.name: _sha(f) for f in sorted(out.iterdir())}
    options = []
    if runtime:
        shutil.copyfile(APP / "packaging/stop-ghrah.cmd", out / "stop-ghrah.cmd")
        receipt["files"]["stop-ghrah.cmd"] = _sha(out / "stop-ghrah.cmd")
        receipt["distribution"] = _runtime(runtime, out)
        shutil.copyfile(APP / "packaging/windows_install.py", out / "windows_install.py")
        options = ["-DBUNDLED"]
        for name in ("runtime.json", "runtime.py", "LICENSE"):
            receipt["files"]["runtime/" + name] = _sha(out / "runtime" / name)
    (out / "host.json").write_text(json.dumps(receipt, indent=2) + "\n")
    shutil.copy2(APP / "src-tauri/icons/icon.ico", out)
    subprocess.run(
        ["makensis", "-V2", "-NOCD", *options, APP / "packaging/windows.nsi"], cwd=out, check=True
    )
    if runtime:
        (out / "remove-runtime.nsh").unlink()
        (out / "windows_install.py").unlink()
        return out / "ghrah-desktop-windows-x86_64.exe"
    return out / "ghrah-observer-windows-x86_64.exe"


def _mac(out: Path, receipt: dict) -> Path:
    releases = _build(MAC)
    app = out / "ghrah Observer.app"
    contents = app / "Contents"
    binary = contents / "MacOS" / HOST
    binary.parent.mkdir(parents=True)
    resources = contents / "Resources"
    resources.mkdir()
    lipo = shutil.which("llvm-lipo") or "lipo"
    subprocess.run([lipo, "-create", *(r / HOST for r in releases), "-output", binary], check=True)
    binary.chmod(0o755)
    config = json.loads((APP / "src-tauri/tauri.conf.json").read_bytes())
    info = {
        "CFBundleExecutable": HOST,
        "CFBundleName": "ghrah Observer",
        "CFBundleIdentifier": config["identifier"],
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": receipt["version"].split("-")[0],
        "CFBundleShortVersionString": receipt["version"].split("-")[0],
        "CFBundleIconFile": "icon.icns",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    shutil.copyfile(APP / "src-tauri/icons/icon.icns", resources / "icon.icns")
    subprocess.run(["rcodesign", "sign", "-C", "/dev/null", app], check=True)
    subprocess.run([lipo, binary, "-verify_arch", "arm64", "x86_64"], check=True)
    subprocess.run(["rcodesign", "print-signature-info", binary], check=True)
    archive = out / "ghrah-observer-macos-universal.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as dest:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                dest.write(path, path.relative_to(out))
    receipt["files"] = {
        str(p.relative_to(out)): _sha(p) for p in sorted(app.rglob("*")) if p.is_file()
    }
    receipt["signing"] = "ad-hoc"
    (out / "host.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return archive


def main() -> None:
    """编译并输出可独立核对的试装包与宿主回执。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("windows-x86_64", "darwin-universal"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    if args.runtime and args.platform != "windows-x86_64":
        parser.error("当前只有 Windows 接受原生 runtime.zip")
    out = args.out.absolute()
    out.mkdir()
    version = tomllib.loads((APP / "src-tauri/Cargo.toml").read_text())["package"]["version"]
    inputs = [
        APP / "Cargo.lock",
        APP / "Cargo.toml",
        APP / "startup/index.html",
        APP / "packaging/client.py",
        APP / "packaging/windows.nsi",
        APP / "src-tauri/Cargo.toml",
        APP / "src-tauri/build.rs",
        APP / "src-tauri/tauri.conf.json",
        APP / "src-tauri/permissions/editor.toml",
        APP / "src-tauri/icons/icon.png",
        APP / "src-tauri/icons/icon.ico",
        APP / "src-tauri/icons/icon.icns",
        *(APP / "src-tauri/src").rglob("*.rs"),
    ]
    if args.runtime:
        inputs.extend(
            APP / "packaging" / name
            for name in (
                "runtime.py",
                "prepare_release.py",
                "windows_runtime.py",
                "windows_install.py",
                "stop-ghrah.cmd",
            )
        )
    receipt = {
        "schema": 1,
        "target": "tauri",
        "host": HOST,
        "entry": "/desktop",
        "platform": args.platform,
        "version": version,
        "runtime_included": args.runtime is not None,
        "source_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=APP, text=True
        ).strip(),
        "dirty": bool(
            subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=APP)
        ),
        "rust": subprocess.check_output(["rustc", "--version"], text=True).strip(),
        "sources": {str(p.relative_to(APP)): _sha(p) for p in sorted(inputs)},
    }
    archive = (
        _windows(out, receipt, args.runtime)
        if args.platform == "windows-x86_64"
        else _mac(out, receipt)
    )
    archive.with_name(archive.name + ".sha256").write_text(f"{_sha(archive)}  {archive.name}\n")


if __name__ == "__main__":
    main()
