"""能力包上传与导入应用服务：配额、分块、提交互斥与错误语义。"""

import asyncio
import base64
import binascii
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from uuid import uuid4

from ghrah_kernel.provider import ProviderFault, ProviderResult

from ghrah_core.entity.ability_import import (
    CHUNK_BYTES,
    IMPORT_ACTIONS,
    IMPORT_MAX_BYTES,
    MAX_PENDING_UPLOADS,
    UPLOAD_TTL_SECONDS,
    StagedArchive,
)
from ghrah_core.legacy.errors import CoreError
from ghrah_core.ports.ability_import import PackageInstallerPort, UploadStagingPort

STATUS_ACTION = IMPORT_ACTIONS[0]
BEGIN_ACTION = IMPORT_ACTIONS[1]
APPEND_ACTION = IMPORT_ACTIONS[2]
FINISH_ACTION = IMPORT_ACTIONS[3]
ABORT_ACTION = IMPORT_ACTIONS[4]


@dataclass(slots=True)
class _Upload:
    """服务层持有的上传状态；不包含临时目录对象。"""

    owner: str
    filename: str
    staged: StagedArchive
    length: int = 0
    expires: float = 0


class AbilityImportService:
    """为 Core 暂存受限上传，同一安装根只有一个提交者。"""

    def __init__(
        self,
        staging: UploadStagingPort,
        packages: PackageInstallerPort,
        root: Path | None,
        *,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        """注入上传暂存与包安装端口，以及可选的受限安装根。"""
        self._staging = staging
        self._packages = packages
        self._root = root
        self._clock = clock
        self._pending: dict[str, _Upload] = {}
        self._committing = 0
        self._lock = asyncio.Lock()

    def close(self) -> None:
        """释放停机时仍未完成的上传。"""
        self._pending.clear()
        self._staging.close()

    async def invoke(self, owner: str | None, action: str, args: dict) -> ProviderResult:
        """按当前调用实例与动作处理上传。"""
        if action == STATUS_ACTION:
            return ProviderResult(
                {"enabled": self._root is not None, "max_bytes": IMPORT_MAX_BYTES}, "NO_EFFECT"
            )
        if self._root is None:
            raise CoreError("PROVIDER_UNAVAILABLE", "Core 未配置能力安装存储")
        if not owner or not isinstance(args, dict):
            raise CoreError("INVALID_ARGUMENT", "上传参数无效")
        if action == BEGIN_ACTION:
            return self._begin(owner, args.get("filename"))
        token = args.get("upload_id")
        upload = self._pending.get(token) if isinstance(token, str) else None
        if upload is None or upload.owner != owner or upload.expires <= self._clock():
            raise CoreError("NOT_FOUND", "上传不存在或已过期")
        if action == APPEND_ACTION:
            return self._append(upload, args.get("data"))
        del self._pending[token]
        if action == ABORT_ACTION:
            self._staging.discard(upload.staged)
            return ProviderResult({}, "NO_EFFECT")
        self._committing += 1
        task = asyncio.create_task(self._finish(upload, self._root))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            self._committing -= 1
            self._staging.discard(upload.staged)

    def _begin(self, owner: str, filename: object) -> ProviderResult:
        now = self._clock()
        for token, entry in list(self._pending.items()):
            if entry.expires <= now:
                self._staging.discard(entry.staged)
                del self._pending[token]
        if len(self._pending) + self._committing >= MAX_PENDING_UPLOADS:
            raise CoreError("BUSY", "尚有上传在处理，请稍后重试")
        if (
            not isinstance(filename, str)
            or len(filename) > 180
            or not filename.lower().endswith(".zip")
            or any(not char.isprintable() or char in "/\\" for char in filename)
        ):
            raise CoreError("UNSUPPORTED_ARCHIVE", "请选择 ZIP 文件")
        token = uuid4().hex
        staged = self._staging.create(token, filename)
        upload = _Upload(owner, filename, staged, expires=now + UPLOAD_TTL_SECONDS)
        self._pending[token] = upload
        return ProviderResult({"upload_id": token}, "NO_EFFECT")

    def _append(self, upload: _Upload, chunk: object) -> ProviderResult:
        if not isinstance(chunk, str) or len(chunk) > (CHUNK_BYTES + 2) // 3 * 4:
            raise CoreError("TOO_LARGE", "上传分块太大")
        try:
            data = base64.b64decode(chunk, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise CoreError("INVALID_ARGUMENT", "上传分块无效") from exc
        if len(data) > CHUNK_BYTES or upload.length + len(data) > IMPORT_MAX_BYTES:
            raise CoreError("TOO_LARGE", "压缩包超过上传上限")
        self._staging.append(upload.staged, data)
        upload.length += len(data)
        upload.expires = self._clock() + UPLOAD_TTL_SECONDS
        return ProviderResult({}, "NO_EFFECT")

    async def _finish(self, upload: _Upload, root: Path) -> ProviderResult:
        prepared = await self._packages.prepare(upload.staged)
        async with self._lock:
            pinned = self._packages.version_digest(prepared.package, prepared.version)
            if pinned is not None and pinned != prepared.digest:
                raise CoreError("CONFLICT", "已登记的版本有不同摘要")
            try:
                result = self._packages.install(root, prepared)
            except OSError as exc:
                raise ProviderFault(
                    "STORAGE_UNAVAILABLE", "无法访问能力安装目录", effect="NO_EFFECT"
                ) from exc
            changed = not result["already_installed"]
            try:
                self._packages.reload()
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise ProviderFault(
                    "STORAGE_UNAVAILABLE",
                    "安装记录已写入，目录暂时不可刷新",
                    effect="EFFECT_OCCURRED" if changed else "NO_EFFECT",
                ) from exc
        return ProviderResult(result, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
