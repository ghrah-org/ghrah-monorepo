# SPDX-License-Identifier: Apache-2.0
"""从交给用户的文件核对客户端。设置 GHRAH_DESKTOP_CLIENTS 可启用制品验收。"""

import hashlib
import json
import os
import plistlib
import struct
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

APP = Path(__file__).resolve().parents[1]
HOST = "ghrah-observer-tauri"
ICONS = APP / "src-tauri/icons"


def _verify_windows_icons(installer: Path) -> None:
    """安装向导的主题可能覆盖应用图标，须核对两个可执行文件的实际资源。"""
    ico = (ICONS / "icon.ico").read_bytes()
    assert struct.unpack_from("<HHH", ico) == (0, 1, 7)
    assert (installer.parent / "icon.png").read_bytes() == (ICONS / "icon.png").read_bytes()
    for path in (installer, installer.parent / (HOST + ".exe")):
        data = path.read_bytes()
        for i, size in enumerate((16, 24, 32, 48, 64, 128, 256)):
            length, offset = struct.unpack_from("<II", ico, 6 + 16 * i + 8)
            frame = ico[offset : offset + length]
            assert struct.unpack_from(">II", frame, 16) == (size, size)
            assert frame in data


@pytest.mark.parametrize("platform", ["linux-x86_64", "darwin-arm64", "windows-arm64"])
def test_rejects_unsupported_client_exports(tmp_path, platform):
    out = tmp_path / "client"
    result = subprocess.run(
        [
            sys.executable,
            APP.parent / "scripts/export_desktop.py",
            "client",
            "--target",
            "tauri",
            "--platform",
            platform,
            "--out",
            out,
        ],
        capture_output=True,
    )
    assert result.returncode == 2
    assert b"--platform" in result.stderr
    assert not out.exists()


def _client(folder: str, filename: str, platform: str) -> tuple[Path, dict]:
    if "GHRAH_DESKTOP_CLIENTS" not in os.environ:
        pytest.skip("请指定包含两个客户端目录的 GHRAH_DESKTOP_CLIENTS")
    root = Path(os.environ["GHRAH_DESKTOP_CLIENTS"]) / folder
    artifact = root / filename
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert (root / (filename + ".sha256")).read_text() == f"{digest}  {filename}\n"
    receipt = json.loads((root / "host.json").read_bytes())
    assert receipt["platform"] == platform
    assert receipt["runtime_included"] is False
    assert receipt["host"] == HOST
    return artifact, receipt


def test_windows_client():
    installer, receipt = _client(
        "windows-x86_64", "ghrah-observer-windows-x86_64.exe", "windows-x86_64"
    )
    assert installer.read_bytes().startswith(b"MZ")
    _verify_windows_icons(installer)
    files = receipt["files"]
    assert set(files) == {HOST + ".exe", "WebView2Loader.dll", "index.html", "icon.png"}
    for name, digest in files.items():
        data = (installer.parent / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest
        if name.endswith((".exe", ".dll")):
            pe = struct.unpack_from("<I", data, 60)[0]
            assert data[pe : pe + 6] == b"PE\0\0\x64\x86"


def _verify_slice(data: bytes, cpu: int, info: bytes, resources: bytes) -> None:
    # 从 Mach-O 加载命令找到签名和部署版本，逐页比对 ad hoc 签名中的 SHA-256。
    assert struct.unpack_from("<III", data)[:2] == (0xFEEDFACF, cpu)
    offset = 32
    commands = {}
    for _ in range(struct.unpack_from("<I", data, 16)[0]):
        cmd, size = struct.unpack_from("<II", data, offset)
        commands[cmd] = offset + 8
        offset += size
    assert struct.unpack_from("<II", data, commands[0x32]) == (1, 12 << 16)
    start, length = struct.unpack_from("<II", data, commands[0x1D])
    signature = data[start : start + length]
    magic, _, count = struct.unpack_from(">III", signature)
    assert magic == 0xFADE0CC0
    slots = dict(struct.unpack_from(">II", signature, 12 + 8 * i) for i in range(count))
    directory = signature[slots[0] :]
    magic, _, _, flags, base, ident, special, pages, limit, size, kind, _, shift = (
        struct.unpack_from(">9I4B", directory)
    )
    assert magic == 0xFADE0C02 and flags & 2
    assert directory[ident:].split(b"\0", 1)[0] == b"org.ghrah.observer.desktop"
    assert (size, kind, limit) == (32, 2, start)
    assert special >= 3
    assert directory[base - size : base] == hashlib.sha256(info).digest()
    assert directory[base - 3 * size : base - 2 * size] == hashlib.sha256(resources).digest()
    page = 1 << shift
    assert pages == (limit + page - 1) // page
    for i in range(pages):
        block = data[i * page : min((i + 1) * page, limit)]
        assert directory[base + i * size : base + (i + 1) * size] == hashlib.sha256(block).digest()


def test_macos_client():
    archive, receipt = _client(
        "macos-universal", "ghrah-observer-macos-universal.zip", "darwin-universal"
    )
    assert receipt["signing"] == "ad-hoc"
    prefix = "ghrah Observer.app/Contents/"
    binary = prefix + "MacOS/" + HOST
    with ZipFile(archive) as app:
        assert app.getinfo(binary).external_attr >> 16 & 0o111 == 0o111
        assert {p: hashlib.sha256(app.read(p)).hexdigest() for p in app.namelist()} == receipt[
            "files"
        ]
        info = app.read(prefix + "Info.plist")
        plist = plistlib.loads(info)
        assert plist["CFBundleExecutable"] == HOST
        assert plist["LSMinimumSystemVersion"] == "12.0"
        assert plist["CFBundleIdentifier"] == "org.ghrah.observer.desktop"
        resources = app.read(prefix + "_CodeSignature/CodeResources")
        icon = app.read(prefix + "Resources/icon.icns")
        assert plist["CFBundleIconFile"] == "icon.icns"
        assert icon == (ICONS / "icon.icns").read_bytes()
        assert (ICONS / "icon.png").read_bytes() in icon
        assert (
            plistlib.loads(resources)["files2"]["Resources/icon.icns"]["hash2"]
            == hashlib.sha256(icon).digest()
        )
        data = app.read(binary)
    assert struct.unpack_from(">II", data) == (0xCAFEBABE, 2)
    entries = [struct.unpack_from(">5I", data, 8 + 20 * i) for i in range(2)]
    assert {entry[0] for entry in entries} == {0x1000007, 0x100000C}
    for cpu, _, start, size, _ in entries:
        _verify_slice(data[start : start + size], cpu, info, resources)


def test_windows_and_linux_share_distribution():
    """核对两个整包使用相同的选包声明、组件内容和依赖锁。"""
    if "GHRAH_DESKTOP_BUNDLES" not in os.environ:
        pytest.skip("请指定包含两个整包目录的 GHRAH_DESKTOP_BUNDLES")
    root = Path(os.environ["GHRAH_DESKTOP_BUNDLES"])
    windows = root / "windows-x86_64"
    runtime = windows / "runtime"
    release = runtime / "release"
    linux = root / "linux-x86_64/portable/release"
    # 两端相同仍可能是同一份旧发行版。再核对本次构建的桌面壳与后端源码。
    packages = linux / "packages"
    shell = packages / "ghrah-observer/web/shell"
    for name in ("app.js", "index.html", "style.css", "vue.js"):
        assert (shell / name).read_bytes() == (
            APP.parent / "ghrah-observer-web/dist" / name
        ).read_bytes()
    (backend,) = (packages / "ghrah-observer-backend/lib/observer").glob("*.whl")
    src = APP.parent / "ghrah-observer-backend/src"
    with ZipFile(backend) as wheel:
        for module in (src / "ghrah_observer_backend/desktop").glob("*.py"):
            assert wheel.read(module.relative_to(src).as_posix()) == module.read_bytes()
    host = json.loads((windows / "host.json").read_bytes())
    assert host["runtime_included"] is True
    assert host["platform"] == "windows-x86_64"
    for base, record in (
        (windows, host),
        (runtime, json.loads((runtime / "runtime.json").read_bytes())),
    ):
        for path, digest in record["files"].items():
            assert hashlib.sha256((base / path).read_bytes()).hexdigest() == digest
    for name in ("packages.toml", "distribution-inputs.json", "runtime-requirements.txt"):
        assert (linux / name).read_bytes() == (release / name).read_bytes()
    raw = (release / "runtime-plan.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == host["distribution"]["plan_sha256"]
    plan = json.loads(raw)
    other = json.loads((linux / "runtime-plan.json").read_bytes())
    assert plan["id"] == other["id"] == "ghrah"
    assert plan["schema"] == other["schema"] == 3
    assert plan["boot"] == other["boot"] == host["distribution"]["boot"]
    assert "observer" in plan["boot"]
    assert plan["target"] in ("windows-amd64", "windows-x86_64")
    assert other["target"] == "linux-x86_64"
    assert sorted(plan["packages"]) == sorted(other["packages"]) == host["distribution"]["members"]
    for name, member in plan["packages"].items():
        assert member["package"]["target"] == "windows-x86_64"
        assert member["files"] == other["packages"][name]["files"]
    installer = windows / "ghrah-desktop-windows-x86_64.exe"
    _verify_windows_icons(installer)
    assert (linux.parent / "icon.png").read_bytes() == (ICONS / "icon.png").read_bytes()
    assert (
        hashlib.sha256(installer.read_bytes()).hexdigest()
        == installer.with_suffix(".exe.sha256").read_text().split()[0]
    )
