"""把临时目录、能力安装器与 MCP 发现接到导入端口上。"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ghrah_core.entity.ability_import import PreparedPackage, StagedArchive
from ghrah_core.legacy.ability.package.import_mcp import McpDeclaration
from ghrah_core.legacy.ability.package.installer import (
    install_package,
    prepare_archive,
    prepare_mcp,
)
from ghrah_core.legacy.ability.package.library import AbilityLibrary
from ghrah_core.legacy.core import Core
from ghrah_core.legacy.errors import CoreError
from ghrah_core.legacy.mcp.runtime import McpTools


class AbilityImportStaging:
    """在数据目录下为每次上传建立并回收独立临时目录。"""

    def __init__(self, root: Path) -> None:
        """记录临时目录的父目录。"""
        self._root = root
        self._directories: dict[str, TemporaryDirectory] = {}

    def create(self, token: str, filename: str) -> StagedArchive:
        """为一个上传令牌建立临时目录并给出归档和工作路径。"""
        directory = TemporaryDirectory(prefix="ability-", dir=self._root)
        self._directories[token] = directory
        workdir = Path(directory.name)
        return StagedArchive(
            token=token,
            filename=filename,
            archive=str(workdir / "archive.zip"),
            workdir=str(workdir),
        )

    def append(self, archive: StagedArchive, data: bytes) -> None:
        """把已校验分块追加写入暂存归档。"""
        with Path(archive.archive).open("ab") as output:
            output.write(data)

    def discard(self, archive: StagedArchive) -> None:
        """回收暂存目录并从适配器索引移除。"""
        directory = self._directories.pop(archive.token, None)
        if directory is not None:
            directory.cleanup()

    def close(self) -> None:
        """停机时回收适配器仍持有的全部临时目录。"""
        for directory in list(self._directories.values()):
            directory.cleanup()
        self._directories.clear()


class AbilityPackageInstaller:
    """调用旧安装器和能力库，将已准备包的安装与刷新暴露为端口。"""

    def __init__(self, core: Core, library: AbilityLibrary, mcp: McpTools | None) -> None:
        """持有摘要查询、安装记录刷新与 MCP 发现所需依赖。"""
        self._core = core
        self._library = library
        self._mcp = mcp

    async def prepare(self, archive: StagedArchive) -> PreparedPackage:
        """在工作线程解包归档，并在需要时发现 MCP 声明后准备安装。"""
        package = await asyncio.to_thread(
            prepare_archive,
            Path(archive.archive),
            Path(archive.workdir) / "source",
            archive.filename,
        )
        if isinstance(package, McpDeclaration):
            if self._mcp is None:
                raise CoreError("MCP_UNAVAILABLE", "Core 未配置 MCP 服务")
            package = await asyncio.to_thread(
                prepare_mcp, package, await self._mcp.discover(package.server)
            )
        identity = package.definition.identity
        return PreparedPackage(
            package=str(identity.full_name),
            version=str(identity.version),
            digest=str(package.lock.package_digest),
            artifact=package,
        )

    def version_digest(self, package: str, version: str) -> str | None:
        """查询已登记包版本的摘要。"""
        return self._core.abilities.catalog.version_digest(package, version)

    def install(self, root: Path, package: PreparedPackage) -> dict[str, Any]:
        """在工作线程把准备包写入安装根并返回安装结果。"""
        return install_package(root, package.artifact)

    def reload(self) -> None:
        """刷新已装配能力库。"""
        self._library.reload()
