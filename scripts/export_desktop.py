# SPDX-License-Identifier: Apache-2.0
"""列出、预检和导出 Observer 桌面，默认浏览器路径没有原生构建依赖。"""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "ghrah-observer-tauri"
APP = ROOT / HOST
PLATFORM = "linux-x86_64"
BINARY = HOST


def _read(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def targets(path: Path) -> dict:
    """严格限制已实现的宿主、平台与导航入口。"""
    spec = _read(path)
    if (
        set(spec) != {"kind", "schema", "targets"}
        or spec["kind"] != "desktop-export"
        or type(spec["schema"]) is not int
        or spec["schema"] != 1
    ):
        raise ValueError("未知的桌面导出清单")
    items = spec["targets"]
    if not isinstance(items, dict) or set(items) != {"browser", "tauri"}:
        raise ValueError("桌面目标必须为 browser 和 tauri")
    if items["browser"] != {"host": "browser", "entry": "/desktop"} or items["tauri"] != {
        "host": HOST,
        "entry": "/desktop",
        "platforms": [PLATFORM, "windows-x86_64", "darwin-arm64", "darwin-x86_64"],
    }:
        raise ValueError("不支持的桌面宿主、入口、平台或多余字段")
    return items


def _output(*args: str) -> str:
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def check(target: str) -> None:
    """在编译前报告所有缺失的本机构建条件。"""
    if target == "browser":
        return
    if target != "tauri" or f"{sys.platform}-{platform.machine()}" != PLATFORM:
        raise ValueError(f"本机 host 仅支持 {PLATFORM}，跨平台试装包请使用 client")
    missing = [name for name in ("rustc", "cargo", "pkg-config", "cc") if not shutil.which(name)]
    if "pkg-config" not in missing:
        for lib in ("webkit2gtk-4.1", "gtk+-3.0", "libsoup-3.0"):
            if subprocess.run(["pkg-config", "--exists", lib]).returncode:
                missing.append(lib)
    if missing:
        raise ValueError("缺少原生构建依赖：" + "、".join(missing))


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _host(out: Path, spec: dict) -> None:
    check("tauri")
    subprocess.run(
        ["cargo", "build", "--release", "--locked", "--offline", "--target-dir", "target"],
        cwd=APP,
        check=True,
    )
    out.mkdir()
    shutil.copy2(APP / "target/release" / BINARY, out / BINARY)
    shutil.copy2(APP / "startup/index.html", out / "index.html")
    shutil.copy2(APP / "src-tauri/icons/icon.png", out / "icon.png")
    files = {p.name: _sha(p) for p in sorted(out.iterdir())}
    sources = [APP / name for name in ("Cargo.toml", "Cargo.lock", "startup/index.html")]
    sources += [
        APP / "src-tauri" / name
        for name in (
            "build.rs",
            "Cargo.toml",
            "tauri.conf.json",
            "permissions/editor.toml",
            "icons/icon.png",
        )
    ]
    sources.extend((APP / "src-tauri/src").rglob("*.rs"))
    receipt = {
        "schema": 1,
        "target": "tauri",
        "host": spec["host"],
        "entry": spec["entry"],
        "platform": PLATFORM,
        "version": _read(APP / "src-tauri/Cargo.toml")["package"]["version"],
        "source_commit": _output("git", "rev-parse", "HEAD"),
        "dirty": bool(
            _output(
                "git",
                "status",
                "--porcelain",
                "--",
                HOST,
                "observer-desktop.toml",
                "scripts/export_desktop.py",
            )
        ),
        "sources": {str(p.relative_to(APP)): _sha(p) for p in sorted(sources)},
        "tauri": next(
            p["version"] for p in _read(APP / "Cargo.lock")["package"] if p["name"] == "tauri"
        ),
        "rust": _output("rustc", "--version"),
        "files": files,
    }
    (out / "host.json").write_text(json.dumps(receipt, indent=2) + "\n")


def _export(args: argparse.Namespace, spec: dict) -> None:
    if args.target != "tauri":
        raise ValueError("浏览器直接使用实例的 /desktop，无需构建宿主或整包")
    out = args.out.absolute()
    if out.exists() or out.is_symlink():
        raise ValueError(f"请指定不存在的输出目录 {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "out"
        if args.command == "update":
            sys.path.insert(0, str(APP / "packaging"))
            from desktop_payload import export

            source = args.host if args.part == "host" else args.runtime
            if args.part != "launcher" and source is None:
                raise ValueError("请指定 --host 原生构建目录或 --runtime 原生基础环境")
            export(stage, args.platform, args.part, source, args.tools)
        elif args.command == "client" or (
            args.command == "bundle" and args.platform == "windows-x86_64"
        ):
            extra = []
            if args.command == "bundle":
                if not args.runtime or any(
                    (args.host, args.release, args.tools, args.uv, args.wheels, args.arch_usr)
                ):
                    raise ValueError("Windows 整包须单独提供 --runtime 对应的原生运行时归档")
                extra = ["--runtime", args.runtime.resolve(strict=True)]
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    APP / "packaging/client.py",
                    "--platform",
                    args.platform,
                    *extra,
                    "--out",
                    stage,
                ],
                check=True,
            )
        elif args.command == "host":
            _host(stage, spec)
        else:
            if args.runtime or not all((args.host, args.release, args.tools, args.uv, args.wheels)):
                raise ValueError("Linux 整包须提供 --host --release --tools --wheels --uv")
            command = [sys.executable, "-I", APP / "packaging/bundle.py", "--out", stage]
            if args.arch_usr:
                command.extend(["--arch-usr", args.arch_usr.resolve(strict=True)])
            for name in ("host", "release", "tools", "wheels", "uv"):
                command.extend([f"--{name}", getattr(args, name).resolve(strict=True)])
            subprocess.run(command, check=True)
        stage.rename(out)
    print(out)


def main() -> None:
    """执行显式选择的导出动作。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    for name in ("check", "host", "bundle", "client", "update"):
        sub = commands.add_parser(name)
        sub.add_argument("--target", default="browser", choices=("browser", "tauri"))
        if name != "check":
            sub.add_argument("--out", required=True, type=Path)
        if name == "update":
            sub.add_argument("--part", choices=("host", "base", "launcher"), required=True)
            sub.add_argument("--platform", choices=(PLATFORM, "windows-x86_64"), required=True)
            for item in ("host", "runtime", "tools"):
                sub.add_argument(f"--{item}", type=Path)
        if name == "client":
            sub.add_argument(
                "--platform", choices=("windows-x86_64", "darwin-universal"), required=True
            )
        if name == "bundle":
            sub.add_argument("--platform", choices=(PLATFORM, "windows-x86_64"), default=PLATFORM)
            sub.add_argument("--runtime", type=Path, help="Windows 原生装配生成的 runtime.zip")
            sub.add_argument("--arch-usr", type=Path)
            for item in ("host", "release", "tools", "wheels", "uv"):
                sub.add_argument(f"--{item}", type=Path)
    args = parser.parse_args()
    try:
        items = targets(ROOT / "observer-desktop.toml")
        if args.command == "list":
            print(json.dumps({"default": "browser", "targets": items}, indent=2))
        elif args.command == "check":
            check(args.target)
            print(args.target, items[args.target]["entry"], "检查通过")
        else:
            _export(args, items[args.target])
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
