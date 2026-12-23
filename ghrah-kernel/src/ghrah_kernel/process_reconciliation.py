# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""管理客户端按精确启动身份核对进程事实，退出消费与超时裁定分开。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .client import InvokeRejectedError, RemoteError

if TYPE_CHECKING:
    from .kernel_client import KernelClient

EXIT_ACK = "process_exit_ack_v1"


def transient_snapshot(error: BaseException) -> bool:
    """只有等待超时与视图过期可以重新读取。"""
    return isinstance(error, TimeoutError) or (
        isinstance(error, RemoteError) and error.code in {"WAIT_TIMEOUT", "SNAPSHOT_EXPIRED"}
    )


async def supervision_snapshot(client: KernelClient) -> dict:
    """整轮快照最多再读一次，不合并两轮观察。"""
    try:
        return await client.process_snapshot()
    except (RemoteError, TimeoutError) as exc:
        if not transient_snapshot(exc):
            raise
    return await client.process_snapshot()


def not_created(error: BaseException | None) -> bool:
    """本地等待结束不证明远端未创建，只接受明确的未派发或无效果回执。"""
    if isinstance(error, InvokeRejectedError):
        return True
    if not isinstance(error, RemoteError) or error.receipt is None:
        return False
    receipt = error.receipt
    return receipt.dispatch_fact == "NOT_DISPATCHED" or (
        receipt.settlement_state == "FAILED"
        and receipt.effect_evidence == "PROVIDER_REPORTED_NO_EFFECT"
    )


@dataclass(frozen=True, slots=True)
class Launch:
    """Kernel 以服务与启动键的组合识别一次派生。"""

    service: str
    key: str

    def check(self, record: dict, domain: str | None = None) -> dict:
        """已知域后不允许同一次操作更换域。"""
        if (
            record.get("service_key") != self.service
            or record.get("spawn_key") != self.key
            or not record.get("domain_id")
            or (domain is not None and record["domain_id"] != domain)
        ):
            raise RuntimeError(f"启动身份与进程域不匹配：{self.service}/{self.key}")
        return record

    def find(self, snapshot: dict, domain: str | None = None) -> dict | None:
        """跨服务的同名键互不相关，同一启动出现多个域则拒绝猜测。"""
        matches = [
            d
            for d in snapshot["domains"]
            if d["service_key"] == self.service and d["spawn_key"] == self.key
        ]
        if len(matches) > 1:
            raise RuntimeError(f"同一启动对应多个域：{self.service}/{self.key}")
        return self.check(matches[0], domain) if matches else None


@dataclass(slots=True)
class ConsumedExit:
    """固定退出结果。提交后即使历史已移出快照，也只能按原身份重试。"""

    launch: Launch
    exit_code: int
    submitted: bool = False


class ExitConfirmations:
    """仅在协商成功后保留已完成本地清理、尚待内核确认的退出。"""

    def __init__(self, client: KernelClient) -> None:
        self.client = client
        self.enabled = getattr(client, "exit_ack_enabled", False) is True
        self.pending: dict[str, ConsumedExit] = {}

    def cleaned(self, launch: Launch, status: dict) -> None:
        """调用方完成撤回和句柄清理后才可登记。"""
        if self.enabled:
            if status["reaped"] is not True or type(status.get("exit_code")) is not int:
                raise RuntimeError("尚未回收进程域")
            domain = launch.check(status)["domain_id"]
            self.pending[domain] = ConsumedExit(launch, status["exit_code"])

    async def flush(self, snapshot: dict) -> None:
        """只在完整快照证实退出且没有遗留裁定时提交，丢失回执按原身份重试。"""
        if not self.pending:
            return
        blocked = {item["domain_id"] for item in snapshot["policy_requests"]}
        by_id = {item["domain_id"]: item for item in snapshot["domains"]}
        for domain, evidence in tuple(self.pending.items()):
            launch = evidence.launch
            status = by_id.get(domain)
            if domain in blocked or (not status and not evidence.submitted):
                continue
            if status:
                if not launch.check(status, domain)["reaped"]:
                    continue
                if status["exit_code"] != evidence.exit_code:
                    raise RuntimeError(f"退出结果不匹配：{domain}")
            identity = {"service_key": launch.service, "spawn_key": launch.key, "domain_id": domain}
            evidence.submitted = True
            receipt = None
            for attempt in range(2):
                try:
                    receipt = await self.client.call(
                        self.client.session["proc_handle"], "ack_exit", identity
                    )
                    break
                except (RemoteError, TimeoutError) as exc:
                    if isinstance(exc, RemoteError) and exc.code == "EXIT_BUSY":
                        # 快照冻结后仍可能产生超时待办，留到下一轮重新核对。
                        evidence.submitted = False
                        break
                    if attempt or not (isinstance(exc, TimeoutError) or exc.code == "WAIT_TIMEOUT"):
                        raise
            if not evidence.submitted:
                continue
            if receipt != {**identity, "confirmed": True} or receipt["confirmed"] is not True:
                raise RuntimeError(f"退出确认回执不匹配：{domain}")
            del self.pending[domain]

    async def finish(self) -> None:
        """停机时复核已清空待办的最终快照。"""
        if self.pending:
            await self.flush(await supervision_snapshot(self.client))
            if self.pending:
                raise RuntimeError(f"退出尚未确认：{', '.join(self.pending)}")
