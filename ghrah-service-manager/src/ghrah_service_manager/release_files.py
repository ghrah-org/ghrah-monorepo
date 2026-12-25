# SPDX-License-Identifier: Apache-2.0
"""在运行前核验发布目录、组件制品和 Python 环境。"""

import hashlib
import importlib.metadata
import importlib.util
import json
import os
import stat
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


def release_path(root: Path, value: str) -> Path:
    """将规范的代内相对路径定位到发布目录。"""
    relative = PurePosixPath(value)
    if (
        relative.is_absolute()
        or relative == PurePosixPath(".")
        or ".." in relative.parts
        or "\\" in value
        or ":" in value
        or "\0" in value
        or relative.as_posix() != value
    ):
        raise ValueError(f"无效的代内相对路径：{value!r}")
    path = root / relative
    if not path.resolve(strict=False).is_relative_to(root):
        raise ValueError(f"发布路径越界：{value}")
    return path


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class ReleaseFiles:
    """已与组件清单和文件摘要核对的发布路径。"""

    def __init__(self, root: Path, components: dict) -> None:
        self.root = root
        self.base = "components"
        self.artifacts: dict[Path, dict] = {}
        self.components: dict[str, dict] = {}
        self.modules: dict[Path, tuple[Path, set[str]]] = {}
        for component, reference in components.items():
            self._component(component, reference)

    @classmethod
    def from_packages(cls, root: Path, plan: dict) -> ReleaseFiles:
        """从运行代的精确包记录取得已核验的制品目录。"""
        from .package_runtime import verify_packages

        files = cls(root, {})
        files.base = "packages"
        files.components = verify_packages(root, plan)
        for package, artifacts in files.components.items():
            for item in artifacts.values():
                files.artifacts[root / files.base / package / item["path"]] = item
        return files

    def _component(self, component: str, reference: dict) -> None:
        if set(reference) != {"manifest", "sha256"}:
            raise ValueError(f"components.{component}: 交付记录字段无效")
        manifest = release_path(self.root, reference["manifest"])
        if (
            reference["manifest"] != f"components/{component}/manifest.json"
            or manifest.is_symlink()
        ):
            raise ValueError(f"components.{component}: 交付记录路径无效")
        if _sha256(manifest) != reference["sha256"]:
            raise ValueError(f"components.{component}: 交付记录摘要不一致")
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if (
            record["kind"] != "component"
            or type(record["schema"]) is not int
            or record["schema"] != 1
            or type(record["component_schema"]) is not int
            or record["component_schema"] not in (3, 4)
            or record["id"] != component
        ):
            raise ValueError(f"components.{component}: 组件交付记录身份不符")
        directory = manifest.parent
        declared = {manifest}
        for artifact in record["artifacts"].values():
            path = release_path(directory, artifact["path"])
            if path in self.artifacts or not path.exists():
                raise ValueError(f"components.{component}: 制品路径不存在或重复 {artifact['path']}")
            self.artifacts[path] = artifact
            for item in artifact["files"]:
                file = release_path(directory, item["path"])
                if file in declared or not file.is_relative_to(path):
                    raise ValueError(f"components.{component}: 制品文件重复或越界 {item['path']}")
                if "link" in item:
                    if not file.is_symlink() or os.readlink(file) != item["link"]:
                        raise ValueError(f"制品符号链接不一致：{item['path']}")
                elif (
                    file.is_symlink()
                    or not file.is_file()
                    or stat.S_IMODE(file.stat().st_mode) != item["mode"]
                    or _sha256(file) != item["sha256"]
                ):
                    raise ValueError(f"制品内容、权限或摘要不一致：{item['path']}")
                declared.add(file)
        actual = {path for path in directory.rglob("*") if path.is_symlink() or not path.is_dir()}
        if actual != declared:
            raise ValueError(f"components.{component}: 交付目录含未核验文件")
        self.components[component] = record["artifacts"]

    def artifact_path(self, component: str, key: str) -> str:
        """仅从指定组件的已核验交付记录解析制品键。"""
        artifact = self.components[component][key]
        return f"{self.base}/{component}/{artifact['path']}"

    def path(self, value: str, *, artifact: bool = False) -> Path:
        """返回经过核验的制品或制品内的资源。"""
        path = release_path(self.root, value)
        if path not in self.artifacts and (
            artifact or not path.exists() or not any(path.is_relative_to(p) for p in self.artifacts)
        ):
            raise ValueError(f"运行描述引用未经核验的制品：{value}")
        return path

    def verify_wheels(self, wheels: dict) -> None:
        """核对当前 Python 中所装的包确实来自本代锁定的 wheel。"""
        for name, wheel in wheels.items():
            path = self.path(wheel, artifact=True)
            artifact = self.artifacts[path]
            if artifact["kind"] != "package" or artifact.get("format") != "wheel":
                raise ValueError(f"{wheel}: 需要 wheel 制品")
            try:
                installed = importlib.metadata.distribution(name)
            except importlib.metadata.PackageNotFoundError as exc:
                raise ValueError(f"当前 Python 未安装本代需要的包 {name}") from exc
            if installed.version != artifact["version"]:
                raise ValueError(f"当前 Python 的 {name} 版本与本代不一致")
            installed_root = Path(installed.locate_file("")).resolve()
            with ZipFile(path) as archive:
                files = set()
                for member in archive.namelist():
                    if member.endswith(("/", ".dist-info/RECORD")):
                        continue
                    if member.split("/", 1)[0].endswith(".data"):
                        raise ValueError(f"{wheel}: 当前运行环境不支持验证重定位的 wheel 数据")
                    location = release_path(installed_root, member)
                    if not location.is_file() or location.read_bytes() != archive.read(member):
                        raise ValueError(f"当前 Python 中 {name} 的文件与制品不一致：{member}")
                    files.add(member)
            self.modules[path] = installed_root, files

    def module(self, value: str, module: str) -> None:
        """验证待启动模块在锁定 wheel 中，并由本代安装的同名包提供。"""
        wheel = self.path(value, artifact=True)
        parts = module.split(".")
        if not all(part.isidentifier() for part in parts):
            raise ValueError(f"无效的 Python 启动模块：{module}")
        prefix = "/".join(parts)
        if wheel not in self.modules:
            raise ValueError(f"启动模块未引用已锁定的 wheel：{module}")
        installed_root, entries = self.modules[wheel]
        if not entries.intersection({f"{prefix}.py", f"{prefix}/__main__.py"}):
            raise ValueError(f"本代 wheel 缺少启动模块：{module}")
        top = parts[0]
        package_paths = entries.intersection({f"{top}.py", f"{top}/__init__.py"})
        spec = importlib.util.find_spec(top)
        if spec is None:
            raise ValueError(f"当前 Python 加载的入口包与本代不一致：{top}")
        if spec.origin:
            locations = {(installed_root / member).resolve() for member in package_paths}
            if Path(spec.origin).resolve() not in locations:
                raise ValueError(f"当前 Python 加载的入口包与本代不一致：{top}")
            return
        # PEP 420 命名空间包没有 __init__.py，origin 为 None。此时必须确认
        # 导入搜索路径确实包含本代安装的目录，并确认目标模块解析到本代文件。
        namespace_paths = {
            Path(location).resolve() for location in spec.submodule_search_locations or ()
        }
        if (installed_root / top).resolve() not in namespace_paths:
            raise ValueError(f"当前 Python 加载的入口包与本代不一致：{top}")
        module_spec = importlib.util.find_spec(module)
        expected = {
            (installed_root / f"{prefix}.py").resolve(),
            (installed_root / prefix / "__init__.py").resolve(),
        }
        if (
            module_spec is None
            or not module_spec.origin
            or Path(module_spec.origin).resolve() not in expected
        ):
            raise ValueError(f"当前 Python 加载的启动模块与本代不一致：{module}")
