# SPDX-License-Identifier: Apache-2.0
"""运行代的包文件核验。服务管理器和离线装配工具共用同一实现。"""

import hashlib
import json
import os
import platform
import stat
import tomllib
from pathlib import Path
from zipfile import ZipFile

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


# 仅接纳通过 _kernel 控制连接、进程监督、快照、流和 RPC 映射对照的组合。
# 包元数据摘要同时固定制品表、文件表及随包的来源与验收回执。
NATIVE_PIN = {
    "id": "ghrah-kernel-rs",
    "version": "0.1.0",
    "revision": 1,
    "target": "linux-x86_64-gnu",
    "sha256": "17df30326f0faef2a1bafdaf5cf3ec87aa39c9a8cf8dfba1e44cb68b353a1282",
}
_NATIVE_METADATA = "2923c5fafc8ca641d09ef23affbe07f4a829ac5b34feed7962d393c64cc5a7c2"
NATIVE_SHA256 = "646de0e069f02db3d38f151b513ed73d3e3593a46e8075e570548c950aac9d7c"
SDK_MODULES = ("ghrah_kernel.kernel_client", "ghrah_kernel.supervisor", "ghrah_kernel.worker")
NAMES_ACTIONS = {"bind", "unbind", "inspect", "replace_bindings", "binding_result"}


def kernel_resource(layout: dict) -> str | None:
    """按包布局版本选择引导用途。旧布局只允许原有的包内引用。"""
    system = layout.get("system", {})
    ref = system.get("kernel", {})
    version = layout.get("schema")
    if layout.get("kind") != "package-distribution" or type(version) is not int:
        raise ValueError("需要正式包布局")
    if version == 1 and "resource" not in ref:
        return None
    if version != 2 or set(ref) != {"resource"} or not isinstance(ref["resource"], str):
        raise ValueError("system.kernel: 布局版本与内核引用不符")
    key = ref["resource"]
    resources = layout.get("resources", {})
    package = NATIVE_PIN["id"]
    if (
        not key
        or not {package, "ghrah-kernel", "ghrah-service-manager"} <= set(layout["members"])
        or resources.get(key)
        != {"package": package, "export": "kernel-host", "format": "executable", "members": []}
        or any(k != key and v["package"] == package for k, v in resources.items())
    ):
        raise ValueError("system.kernel: 需要专用内核包、唯一公开入口、SDK 和管理器")
    runtime = system["runtime"]
    if runtime["id"] != "python" or type(runtime["schema"]) is not int or runtime["schema"] != 1:
        raise ValueError("system.runtime: 管理器需要 Python")
    return key


def check_native_file(directory: Path, catalog: dict) -> None:
    """校验公开键和单文件，摘要绑定已验证的 ELF 架构、ABI 和启动接口。"""
    item = catalog.get("kernel-host")
    path = directory / "bin/ghrah-kernel-rs"
    if (
        item
        != {
            "export": "kernel-host",
            "kind": "executable",
            "format": "executable",
            "path": "bin/ghrah-kernel-rs",
        }
        or any(p.is_symlink() or p.is_junction() for p in (directory, path.parent, path))
        or not path.is_file()
        or path.stat().st_nlink != 1
        or stat.S_IMODE(path.stat().st_mode) != 0o755
        or not os.access(path, os.X_OK)
        or _digest(path) != NATIVE_SHA256
    ):
        raise ValueError("system.kernel: 公开入口、文件或已验收的内核摘要不符")
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise ValueError("system.kernel: 宿主架构不符")
    try:
        libc, version = os.confstr("CS_GNU_LIBC_VERSION").split()
        if libc != "glibc" or tuple(map(int, version.split("."))) < (2, 34):
            raise ValueError
    except (AttributeError, OSError, ValueError) as exc:
        raise ValueError("system.kernel: 需要 glibc 2.34 或更新版本") from exc


def _native_bindings(root: Path, plan: dict, catalog: dict) -> None:
    assembly = plan["assembly"]
    for name, key in (("distribution-lock.json", "lock"), ("distribution-inputs.json", "inputs")):
        path = root / name
        if path.is_symlink() or not path.is_file() or _digest(path) != fingerprint(assembly[key]):
            raise ValueError(f"{name}: 代内声明与运行计划不符")
    path = root / "packages.toml"
    if path.is_symlink() or not path.is_file() or _digest(path) != assembly["layout_sha256"]:
        raise ValueError("装配声明摘要不符")
    layout = tomllib.loads(path.read_text(encoding="utf-8"))
    key = kernel_resource(layout)
    pins = {p["id"]: p for p in assembly["lock"]["members"]}
    package = NATIVE_PIN["id"]
    system = plan["system"]
    if (
        not key
        or layout["id"] != plan["id"]
        or layout["version"] != plan["version"]
        or sorted(layout["members"]) != sorted(pins)
        or layout["resources"] != assembly["inputs"]["resources"]
        or layout["system"].get("names") != system.get("names")
        or layout["system"]["runtime"]["options"]["version"] != system["python_version"]
        or assembly["uses"].get("system.kernel") != key
        or list(assembly["uses"].values()).count(key) != 1
        or fingerprint(pins.get(package)) != fingerprint(NATIVE_PIN)
        or sorted(layout["boot"]["enabled"]) != plan["boot"]
        or any(set(layout.get(area, {})) != plan[area].keys() for area in ("services", "templates"))
        or plan["target"] != "linux-x86_64"
        or assembly["snapshot_target"] != NATIVE_PIN["target"]
        or fingerprint(plan["packages"][package]["package"]) != _NATIVE_METADATA
    ):
        raise ValueError("system.kernel: 布局、用途、目标或已验收的包身份不符")
    for area in ("services", "templates"):
        for name, choice in layout.get(area, {}).items():
            if assembly["inputs"]["services"][name] != {
                "package": choice["package"],
                "definition": choice["definition"],
            }:
                raise ValueError(f"{area}.{name}: 服务来源与装配声明不符")
    check_native_file(root / "packages" / package, catalog[package])
    sdk = plan["wheels"].get("ghrah-kernel")
    if (
        not sdk
        or sdk != "packages/ghrah-kernel/" + catalog["ghrah-kernel"]["wheel"]["path"]
        or system["manager"] != plan["wheels"].get("ghrah-service-manager")
        or not system["manager"].startswith("packages/ghrah-service-manager/")
    ):
        raise ValueError("缺少锁定的 SDK 或管理器")
    with ZipFile(root / sdk) as wheel:
        if any(module.replace(".", "/") + ".py" not in wheel.namelist() for module in SDK_MODULES):
            raise ValueError("SDK 缺少客户端、监督或 Worker 模块")
    name = system.get("names")
    if not plan["services"] and not plan["templates"] and name is None:
        return
    service = plan["services"].get(name)
    if (
        not service
        or name not in plan["boot"]
        or service["dependencies"]
        or service.get("restart", {}).get("policy") == "on-failure"
        or service["provider"] != "namespace"
        or service["kind"] != "namespace"
        or set(service["schemes"]) != {"ns"}
        or assembly["inputs"]["services"][name]
        != {"package": "ghrah-kernel", "definition": "names"}
        or service["entry"]
        != {"type": "python-module", "path": sdk, "module": "ghrah_kernel.integration.entry"}
        or service["definition"]["path"]
        != ("packages/ghrah-kernel/" + catalog["ghrah-kernel"]["@names"]["path"])
        or service["schemes"]["ns"]["contract"] != "ghrah.namespace/v1"
        or sorted(service["schemes"]["ns"]["actions"]) != sorted(NAMES_ACTIONS)
    ):
        raise ValueError("system.names: 需要锁定的 SDK 命名根和完整动作")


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
    if "system.kernel" in uses:
        raise ValueError("服务不能占用内核引导用途")
    if plan["schema"] == 4:
        uses["system.kernel"] = plan["system"]["kernel"]
    elif plan["schema"] != 3 or plan["system"]["kernel"] != plan["wheels"].get("ghrah-kernel"):
        raise ValueError("旧包运行计划只支持锁定的 Python 内核")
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
    if plan["schema"] == 4:
        _native_bindings(root, plan, catalog)
    return catalog
