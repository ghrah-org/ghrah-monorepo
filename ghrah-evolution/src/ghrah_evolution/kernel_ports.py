"""自进化经 Kernel 调用的外部端口适配；不读取其他模块的数据库。"""

from __future__ import annotations

from typing import Any, Protocol

from ghrah_kernel.client import RemoteError

from .ports import PortUnavailable, QualityInspection

_TRANSIENT_CODES = frozenset(
    ("PROVIDER_UNAVAILABLE", "SERVICE_UNAVAILABLE", "HANDLE_NOT_FOUND", "BUSY", "WAIT_TIMEOUT")
)
_VERDICTS = {"pass": "passed", "reject": "rejected", "inconclusive": "inconclusive"}


class BoundCaller(Protocol):
    """Kernel Caller 中打开、调用、关闭受授权句柄的最小接口。"""

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        """打开资源并返回句柄与实例证据。"""
        ...

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        """在句柄上执行一次同步动作。"""
        ...

    async def close(self, handle: str) -> Any:
        """释放本次调用打开的句柄。"""
        ...


def _invalid_view(message: str) -> QualityInspection:
    return QualityInspection(
        inspection_id="",
        status="failed",
        error_code="QUALITY_PROTOCOL_INVALID",
        error_message=message,
    )


class KernelQualityChecker:
    """经稳定 quality 路径调用另一个模块的只读/提交动作并归一化状态。"""

    def __init__(self, caller: BoundCaller | None, *, path: str):
        if caller is None:
            raise ValueError("quality_binding 需要可用的 Kernel Caller")
        self._caller = caller
        self._path = path

    async def _invoke(self, action: str, arguments: dict[str, Any]) -> Any:
        try:
            receipt = await self._caller.open_receipt(self._path, actions=[action])
            handle = receipt.get("handle_id") if isinstance(receipt, dict) else None
            if not isinstance(handle, str) or not handle:
                raise PortUnavailable("QUALITY_UNAVAILABLE", "Quality 绑定未返回有效句柄")
            try:
                return await self._caller.call(handle, action, arguments)
            finally:
                await self._caller.close(handle)
        except RemoteError as exc:
            raise PortUnavailable(
                exc.code, str(exc), retryable=exc.code in _TRANSIENT_CODES
            ) from exc
        except PortUnavailable:
            raise
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise PortUnavailable(
                "QUALITY_UNAVAILABLE", "Quality 调用暂不可达", retryable=True
            ) from exc

    async def submit(
        self, *, submit_key: str, subject: dict[str, str], policy_id: str
    ) -> QualityInspection:
        """提交质检并把已受理任务映射为自进化的待轮询评估。"""
        try:
            view = await self._invoke(
                "inspection_submit",
                {"idempotency_key": submit_key, "subject": subject, "policy_id": policy_id},
            )
        except PortUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - 外部协议失败显式落到评估失败
            return _invalid_view(f"质检提交返回异常: {exc}")
        if not isinstance(view, dict):
            return _invalid_view("质检提交回执不是对象")
        inspection_id = view.get("inspection_id")
        status = view.get("status")
        if not isinstance(inspection_id, str) or not inspection_id:
            return _invalid_view("质检提交回执缺少检查标识")
        if status not in ("queued", "running", "succeeded", "failed", "cancelled"):
            return _invalid_view("质检提交回执包含未知状态")
        return QualityInspection(inspection_id=inspection_id, status="pending")

    async def get(self, inspection_id: str) -> QualityInspection:
        """读取检查并映射 succeeded + verdict 为通过、拒绝或无结论。"""
        try:
            view = await self._invoke("inspection_get", {"inspection_id": inspection_id})
        except PortUnavailable as exc:
            if exc.retryable:
                raise
            return QualityInspection(
                inspection_id=inspection_id,
                status="failed",
                error_code=exc.code,
                error_message=exc.message,
            )
        return _normalise_view(inspection_id, view)

    async def cancel(self, inspection_id: str) -> None:
        """按当前修订提交取消意图；终态检查不重复取消。"""
        view = await self._invoke("inspection_get", {"inspection_id": inspection_id})
        if not isinstance(view, dict):
            raise PortUnavailable("QUALITY_PROTOCOL_INVALID", "质检视图不是对象", retryable=False)
        status = view.get("status")
        if status in ("succeeded", "failed", "cancelled"):
            return
        revision = view.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise PortUnavailable(
                "QUALITY_PROTOCOL_INVALID", "质检视图缺少有效修订", retryable=False
            )
        key = f"evolution-cancel-{inspection_id}-{revision}"
        await self._invoke(
            "inspection_cancel",
            {"inspection_id": inspection_id, "expected_revision": revision, "idempotency_key": key},
        )


def _normalise_view(inspection_id: str, view: object) -> QualityInspection:
    if not isinstance(view, dict):
        return _invalid_view("质检视图不是对象")
    returned_id = view.get("inspection_id")
    if returned_id != inspection_id:
        return _invalid_view("质检视图标识与请求不一致")
    status = view.get("status")
    if status in ("queued", "running"):
        return QualityInspection(inspection_id=inspection_id, status="pending")
    if status == "cancelled":
        return QualityInspection(inspection_id=inspection_id, status="cancelled")
    error = view.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    if status == "failed":
        return QualityInspection(
            inspection_id=inspection_id,
            status="failed",
            error_code=code if isinstance(code, str) else "QUALITY_FAILED",
            error_message=message if isinstance(message, str) else "质检执行失败",
        )
    if status == "succeeded":
        report = view.get("report")
        verdict = view.get("verdict")
        mapped = _VERDICTS.get(verdict) if isinstance(verdict, str) else None
        if mapped is None or not isinstance(report, dict):
            return _invalid_view("质检成功视图缺少有效判定或报告")
        return QualityInspection(inspection_id=inspection_id, status=mapped, report=report)
    return _invalid_view("质检视图包含未知状态")
