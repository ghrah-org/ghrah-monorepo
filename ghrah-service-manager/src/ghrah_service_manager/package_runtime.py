# SPDX-License-Identifier: Apache-2.0
"""运行代的包文件核验。服务管理器和离线装配工具共用同一实现。"""

import hashlib
import json
import os
import stat
from pathlib import Path

from packaging.utils import parse_wheel_filename

from .service_contract import check_service_artifacts, identifier, load_service


def fingerprint(value: object) -> str:
    """对运行代内的规范 JSON 数据计算摘要。"""
    data = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _files(directory: Path, table: list) -> set[str]:
    expected = {item["path"]: item for item in table}
    actual = set()
    for path in directory.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"运行代禁止链接 {path}")
        if path.is_dir():
            continue
        name = path.relative_to(directory).as_posix()
        item = expected.get(name)
        info = path.stat()
        if (
            not item
            or not stat.S_ISREG(info.st_mode)
            or info.st_size != item["size"]
            # Windows 只能按只读属性判断可写性，执行位由文件类型决定。
            or item["mode"] not in (0o644, 0o755)
            or (os.name == "nt" and not info.st_mode & stat.S_IWRITE)
            or (os.name != "nt" and stat.S_IMODE(info.st_mode) != item["mode"])
            or _digest(path) != item["sha256"]
        ):
            raise ValueError(f"运行代文件、大小、模式或摘要不符 {path}")
        actual.add(name)
    if len(actual) != len(table) or actual != expected.keys():
        raise ValueError(f"{directory}: 包文件缺失或重复")
    return actual


def _catalog(directory: Path, artifacts: list, files: set[str]) -> dict:
    catalog = {}
    definitions = {}
    claimed = set()
    for item in artifacts:
        path, fmt = item["path"], item["format"]
        tree = path.endswith("/")
        members = {p for p in files if p.startswith(path)} if tree else {path} & files
        if not members or members & claimed or (tree and path == "/"):
            raise ValueError(f"{directory}: 制品重复或缺失 {path}")
        claimed.update(members)
        key = item.get("name") or item.get("export")
        kind = {"wheel": "package", "executable": "executable"}.get(fmt, "assets")
        entry = {**item, "kind": kind, "path": path.removesuffix("/")}
        if fmt == "ghrah-service":
            service = load_service(directory / path)
            if key or service["schema"] != 2 or service["id"] in definitions:
                raise ValueError(f"{directory}: 服务身份无效或重复")
            definitions[service["id"]] = service
            key = "@" + service["id"]
        if fmt == "wheel":
            entry["version"] = str(parse_wheel_filename(Path(path).name)[1])
        if not key:
            continue
        if key in catalog:
            raise ValueError(f"{directory}: 制品键重复 {key}")
        catalog[key] = entry
    for service in definitions.values():
        check_service_artifacts(service, catalog, str(directory))
    return catalog


def inventory(root: Path, lock: dict, packages: dict) -> dict[str, dict]:
    """只索引锁内包，服务按定义 ID 解析，普通制品键只在包内有效。"""
    base = root / "packages"
    pins = {p["id"]: p for p in lock["members"]}
    if (
        lock["kind"] != "distribution-lock"
        or lock["schema"] != 1
        or len(pins) != len(lock["members"])
        or lock["id"] in pins
        or pins.keys() != packages.keys()
        or base.is_symlink()
        or base.is_junction()
        or {p.name for p in base.iterdir()} != pins.keys()
    ):
        raise ValueError("发行版锁与代内包集合不一致")
    result = {}
    for name, pin in pins.items():
        directory = base / identifier(name)
        meta, table = packages[name]["package"], packages[name]["files"]
        if (
            directory.is_symlink()
            or directory.is_junction()
            or not directory.is_dir()
            or meta["kind"] != "package"
            or meta["schema"] != 2
            or any(meta[k] != pin[k] for k in ("id", "version", "revision", "target"))
            or fingerprint(table) != meta["files_sha256"]
        ):
            raise ValueError(f"{name}: 包身份或文件表摘要不符")
        result[name] = _catalog(directory, meta["artifacts"], _files(directory, table))
    return result


def _bindings(plan: dict, catalog: dict) -> None:
    assembly = plan["assembly"]
    inputs = assembly["inputs"]
    if (
        inputs["kind"] != "distribution-inputs"
        or inputs["schema"] != 1
        or inputs["id"] != plan["id"]
        or assembly["lock"]["id"] != plan["id"]
        or assembly["target"] != plan["target"]
    ):
        raise ValueError("运行输入身份与发行版不一致")
    instances = plan["services"] | plan["templates"]
    services = {}
    uses = {}
    expected_web = {}
    for name, service in instances.items():
        ref = service["definition"]
        services[name] = {"package": ref["component"], "definition": ref["id"]}
        if service["kind"] == "observer":
            if "service_declaration" in service["settings"]:
                raise ValueError("Observer 服务定义由管理器提供")
            for pointer, required in (
                ("/web_root", {"index.html", "app.js", "style.css", "vue.js"}),
                ("/style_root", {"theme.css"}),
            ):
                matches = [p for p in service["projections"] if p["to"] == pointer]
                if len(matches) != 1 or matches[0]["kind"] != "release-path":
                    raise ValueError(f"Observer 缺少公开资源投影 {pointer}")
                expected_web[matches[0]["source"]] = required
        for projection in service["projections"]:
            if projection["kind"] == "release-path":
                uses[projection["source"]] = projection["path"]
    for publisher, publication in plan.get("observer_publications", {}).items():
        uses[f"integrations.observer.{publisher}"] = publication["assets"]
    if services != inputs["services"] or uses.keys() != assembly["uses"].keys():
        raise ValueError("服务或资源引用与发行版输入不一致")
    if set(assembly["uses"].values()) != inputs["resources"].keys():
        raise ValueError("公开资源用途与发行版输入不一致")
    for usage, key in assembly["uses"].items():
        ref = inputs["resources"][key]
        if usage in expected_web and (
            ref["format"] != "web-assets" or not expected_web[usage].issubset(ref["members"])
        ):
            raise ValueError(f"{usage}: Observer 目录缺少必需成员")
        package = ref["package"]
        item = catalog[package][ref["export"]]
        path = f"packages/{package}/{item['path']}"
        members = {f["path"] for f in plan["packages"][package]["files"]}
        if (
            item.get("export") != ref["export"]
            or item["format"] != ref["format"]
            or uses[usage] != path
            or any(f"{item['path']}/{p}" not in members for p in ref["members"])
        ):
            raise ValueError(f"{usage}: 公开资源、路径或必需成员不符")


def verify_packages(root: Path, plan: dict) -> dict[str, dict]:
    """在安装原生环境前及启动前分别检查代内文件和运行输入。"""
    assembly = plan["assembly"]
    pins = root / "runtime-requirements.txt"
    if (
        fingerprint({k: v for k, v in plan.items() if k != "source_commit"})
        != plan["source_commit"]
        or pins.is_symlink()
        or _digest(pins) != assembly["requirements_sha256"]
    ):
        raise ValueError("运行描述或原生依赖锁摘要不符")
    catalog = inventory(root, assembly["lock"], plan["packages"])
    wheels = {}
    for package, artifacts in catalog.items():
        for item in artifacts.values():
            if item["format"] == "wheel":
                key = parse_wheel_filename(Path(item["path"]).name)[0]
                if key in wheels:
                    raise ValueError(f"引导或依赖 wheel 重复 {key}")
                wheels[key] = f"packages/{package}/{item['path']}"
    if wheels != plan["wheels"] or not wheels:
        raise ValueError("原生环境与锁定的 wheel 集合不符")
    _bindings(plan, catalog)
    return catalog
