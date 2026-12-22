"""能力包导入所需的上传暂存与包安装端口。"""

from pathlib import Path
from typing import Any, Protocol

from ghrah.entity.ability_import import (
    PreparedPackage,
    StagedArchive,
)


class UploadStagingPort(Protocol):
    """隔离临时目录、归档文件写入与停机清理。"""

    def create(self, token: str, filename: str) -> StagedArchive:
        """为一个上传令牌建立受限暂存目录和归档路径。"""
        ...

    def append(self, archive: StagedArchive, data: bytes) -> None:
        """把校验后的原始字节追加到归档。"""
        ...

    def discard(self, archive: StagedArchive) -> None:
        """释放一个上传的暂存目录；重复调用应安全。"""
        ...

    def close(self) -> None:
        """停机时释放所有仍由适配器持有的暂存目录。"""
        ...


class PackageInstallerPort(Protocol):
    """隔离能力包解包、MCP 发现、安装和库刷新。"""

    async def prepare(self, archive: StagedArchive) -> PreparedPackage:
        """解包归档并按需完成 MCP 准备，不接触已安装目录。"""
        ...

    def version_digest(self, package: str, version: str) -> str | None:
        """读取已登记版本的摘要；未登记时返回空。"""
        ...

    def install(self, root: Path, package: PreparedPackage) -> dict[str, Any]:
        """把准备完成的能力包安装到安装根，返回安装结果。"""
        ...

    def reload(self) -> None:
        """安装完成后刷新能力库；失败由调用方按效果状态映射。"""
        ...
