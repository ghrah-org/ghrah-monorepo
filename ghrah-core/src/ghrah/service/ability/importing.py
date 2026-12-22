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

from ghrah.entity.ability_import import (
    CHUNK_BYTES,
    IMPORT_ACTIONS,
    IMPORT_MAX_BYTES,
    MAX_PENDING_UPLOADS,
    UPLOAD_TTL_SECONDS,
    StagedArchive,
)
from ghrah.legacy.errors import CoreError
from ghrah.ports.ability_import import (
    PackageInstallerPort,
    UploadStagingPort,
)
from ghrah_kernel.provider import ProviderFault, ProviderResult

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
            return self.status()
        self._require_owner(owner)
        if not isinstance(args, dict):
            raise CoreError("INVALID_ARGUMENT", "上传参数无效")
        if action == BEGIN_ACTION:
            return self.begin(owner, filename=args.get("filename"))
        token = args.get("upload_id")
        if action == APPEND_ACTION:
            return self.append(owner, upload_id=token, data=args.get("data"))
        if action == ABORT_ACTION:
            return self.abort(owner, upload_id=token)
        if action == FINISH_ACTION:
            return await self.finish(owner, upload_id=token)
        raise CoreError("INVALID_ARGUMENT", "未知上传动作")

    def status(self) -> ProviderResult:
        """报告当前安装根是否启用及上传上限。"""
        return ProviderResult(
            {"enabled": self._root is not None, "max_bytes": IMPORT_MAX_BYTES}, "NO_EFFECT"
        )

    def _require_owner(self, owner: str | None) -> None:
        if self._root is None:
            raise CoreError("PROVIDER_UNAVAILABLE", "Core 未配置能力安装存储")
        if not owner:
            raise CoreError("INVALID_ARGUMENT", "上传参数无效")

    def _upload(self, owner: str | None, token: str) -> _Upload:
        self._require_owner(owner)
        upload = self._pending.get(token) if isinstance(token, str) else None
        if upload is None or upload.owner != owner or upload.expires <= self._clock():
            raise CoreError("NOT_FOUND", "上传不存在或已过期")
        return upload

    def abort(self, owner: str | None, *, upload_id: str) -> ProviderResult:
        """仅撤销调用域持有的活动上传。"""
        upload = self._upload(owner, upload_id)
        del self._pending[upload_id]
        self._staging.discard(upload.staged)
        return ProviderResult({}, "NO_EFFECT")

    async def finish(self, owner: str | None, *, upload_id: str) -> ProviderResult:
        """独占消费上传，收到取消时仍等待安装结算并回收资源。"""
        upload = self._upload(owner, upload_id)
        assert self._root is not None
        del self._pending[upload_id]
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

    def begin(self, owner: str | None, *, filename: object) -> ProviderResult:
        """以已核定的调用域创建有期限的上传。"""
        self._require_owner(owner)
        assert owner is not None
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

    def append(self, owner: str | None, *, upload_id: str, data: object) -> ProviderResult:
        """校验调用域、容量和编码后追加一块数据。"""
        upload = self._upload(owner, upload_id)
        chunk = data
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
