# SPDX-License-Identifier: Apache-2.0
"""服务固定命名入口的占位、条件发布和回执对账。"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field

from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient

from .manifest import SCOPE

_UNKNOWN = {"WAIT_TIMEOUT", "TIMEOUT", "DEADLINE_EXCEEDED", "PROVIDER_UNAVAILABLE"}


class PublicationConflictError(RuntimeError):
    """该批挂载已经由另一项操作修改。"""


@dataclass(slots=True)
class BindingBatch:
    """一次换绑的固定请求及已确认回执。"""

    changes: list[dict]
    identifier: str = field(default_factory=lambda: secrets.token_hex(16))
    requested: bool = False
    receipt: dict | None = None
    fence: BindingBatch | None = None


class BindingPublisher:
    """按路径跟踪已确认的最高修订，同一操作始终使用原编号和条件。"""

    def __init__(self, client: KernelClient) -> None:
        self.client = client
        self.handle: str | None = None
        self.revisions: dict[str, int] = {}

    def batch(
        self, targets: dict, *, revision: dict | None = None, domain: str | None = None
    ) -> BindingBatch:
        """生成一组共享 Scope 的条件发布或撤回。"""
        expected = self.revisions if revision is None else revision
        return BindingBatch(
            [
                {
                    "path": path,
                    "revision": expected.get(path),
                    "target": target,
                    "domain_id": domain,
                }
                for path, target in targets.items()
            ]
        )

    async def _lookup(self, batch: BindingBatch) -> dict | None:
        response = await self.client.call(
            self.handle, "binding_result", {"scope": SCOPE, "operation_id": batch.identifier}
        )
        return response["result"]

    async def _send(self, batch: BindingBatch, ensure_current: Callable[[], None] | None) -> dict:
        for _ in range(2):
            if ensure_current is not None:
                ensure_current()
            batch.requested = True
            try:
                return await self.client.call(
                    self.handle,
                    "replace_bindings",
                    {
                        "scope": SCOPE,
                        "operation_id": batch.identifier,
                        "changes": batch.changes,
                    },
                )
            except RemoteError as exc:
                if exc.code not in _UNKNOWN:
                    raise
            except OSError:
                pass
            if receipt := await self._lookup(batch):
                return receipt
        raise RuntimeError(f"命名发布待核对：{batch.identifier}")

    def _revisions(self, batch: BindingBatch) -> dict[str, int]:
        receipt = batch.receipt
        if receipt.get("error") == "BINDING_CONFLICT":
            raise PublicationConflictError(receipt["message"])
        if "error" in receipt:
            raise ValueError(receipt["message"])
        revisions = receipt["revisions"]
        for path, revision in revisions.items():
            self.revisions[path] = max(revision, self.revisions.get(path, 0))
        return revisions

    async def commit(
        self, batch: BindingBatch, *, ensure_current: Callable[[], None] | None = None
    ) -> dict[str, int]:
        """确认一次操作的完整提交，在回执未知时以原 ID 查询或重试。"""
        if batch.receipt is None:
            batch.receipt = await self._send(batch, ensure_current)
        return self._revisions(batch)

    async def cancel(self, batch: BindingBatch) -> dict[str, int]:
        """核对取消前是否已提交，或使原批次的修订条件失效。"""
        if not batch.requested:
            return {}
        if batch.receipt is None:
            batch.receipt = await self._lookup(batch)
        if batch.receipt is None:
            if batch.fence is None:
                batch.fence = BindingBatch([{**change, "target": None} for change in batch.changes])
            try:
                await self.commit(batch.fence)
                return {}
            except PublicationConflictError:
                batch.receipt = await self._lookup(batch)
                if batch.receipt is None:
                    raise RuntimeError(f"取消的命名发布仍待核对：{batch.identifier}") from None
        return self._revisions(batch) if "revisions" in batch.receipt else {}
