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
