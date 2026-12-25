# SPDX-License-Identifier: Apache-2.0
"""打包独立桌面客户端。只消耗本次编译的原生宿主，不携带发行版实例。"""

import argparse
import hashlib
import json
import plistlib
import shutil
import struct
import subprocess
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

APP = Path(__file__).resolve().parents[1]
HOST = "ghrah-observer-tauri"
WINDOWS = "x86_64-pc-windows-gnu"
MAC = ("aarch64-apple-darwin", "x86_64-apple-darwin")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build(triples: tuple[str, ...]) -> list[Path]:
    command = ["cargo", "build", "--release", "--offline", "--locked", "--target-dir", "target"]
    for triple in triples:
        command.extend(["--target", triple])
    subprocess.run(command, cwd=APP, check=True)
    return [APP / "target" / triple / "release" for triple in triples]


def _windows(out: Path, receipt: dict) -> Path:
    (release,) = _build((WINDOWS,))
    for name in (HOST + ".exe", "WebView2Loader.dll"):
        shutil.copy2(release / name, out)
    shutil.copy2(APP / "startup/index.html", out)
    shutil.copy2(APP / "src-tauri/icons/icon.png", out)
    receipt["files"] = {f.name: _sha(f) for f in sorted(out.iterdir())}
    (out / "host.json").write_text(json.dumps(receipt, indent=2) + "\n")
    shutil.copy2(APP / "src-tauri/icons/icon.ico", out)
    subprocess.run(["makensis", "-V2", "-NOCD", APP / "packaging/windows.nsi"], cwd=out, check=True)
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
    png = (APP / "src-tauri/icons/icon.png").read_bytes()
    (resources / "icon.icns").write_bytes(
        struct.pack(">4sI4sI", b"icns", len(png) + 16, b"ic07", len(png) + 8) + png
    )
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
    args = parser.parse_args()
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
        APP / "src-tauri/icons/icon.png",
        APP / "src-tauri/icons/icon.ico",
        *(APP / "src-tauri/src").rglob("*.rs"),
    ]
    receipt = {
        "schema": 1,
        "target": "tauri",
        "host": HOST,
        "entry": "/desktop",
        "platform": args.platform,
        "version": version,
        "runtime_included": False,
        "source_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=APP, text=True
        ).strip(),
        "dirty": bool(
            subprocess.check_output(["git", "status", "--porcelain", "--", "."], cwd=APP)
        ),
        "rust": subprocess.check_output(["rustc", "--version"], text=True).strip(),
        "sources": {str(p.relative_to(APP)): _sha(p) for p in sorted(inputs)},
    }
    archive = _windows(out, receipt) if args.platform == "windows-x86_64" else _mac(out, receipt)
    archive.with_name(archive.name + ".sha256").write_text(f"{_sha(archive)}  {archive.name}\n")


if __name__ == "__main__":
    main()
