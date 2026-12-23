"""自进化运行时依赖的端口协议、数据载体与显式不可用的生产默认实现。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol


class Clock(Protocol):
    """服务时钟端口。"""

    def now(self) -> datetime:
        """返回当前带时区时间。"""
        ...


class SystemClock:
    """基于系统 UTC 时钟的默认实现。"""

    def now(self) -> datetime:
        """返回当前 UTC 时间。"""
        return datetime.now(UTC)


class IdStore(Protocol):
    """服务生成不透明标识的端口。"""

    def new_id(self) -> str:
        """生成一个新的唯一标识。"""
        ...


class Uuid7Store:
    """基于 UUIDv7 的默认标识生成器。"""

    def new_id(self) -> str:
        """生成一个 UUIDv7 字符串。"""
        return str(uuid.uuid7())


class PortUnavailable(Exception):  # noqa: N818 - 领域稳定错误名，保留以匹配线格式契约
    """外部端口不可用或明确拒绝；不伪装成成功。"""

    def __init__(
        self,
        code: str = "DEPENDENCY_UNAVAILABLE",
        message: str = "依赖端口尚未接入",
        *,
        retryable: bool = True,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def error_dict(self) -> dict[str, object]:
        """返回可持久化的结构化错误。"""
        return {"code": self.code, "message": self.message, "retryable": self.retryable}


@dataclass(frozen=True, slots=True)
class EvidencePage:
    """Core 固定执行代前缀的一页只读证据。"""

    items: tuple[dict[str, Any], ...]
    next_cursor: str | None
    complete: bool
    omitted_count: int = 0


class EvidenceReader(Protocol):
    """读取固定执行代证据前缀的只读端口（Core `agent_evidence_read`）。"""

    async def read(self, source: dict[str, Any], *, cursor: str | None, limit: int) -> EvidencePage:
        """读取一页按 seq 稳定的证据。"""
        ...


class UnavailableEvidenceReader:
    """Core 证据读取尚未接入时的默认实现，始终明确失败。"""

    async def read(self, source: dict[str, Any], *, cursor: str | None, limit: int) -> EvidencePage:
        """报告 Core 证据端口不可用，不返回伪造证据。"""
        del source, cursor, limit
        raise PortUnavailable(
            "DEPENDENCY_UNAVAILABLE", "Core 只读执行证据接口 agent_evidence_read 尚未接入"
        )


@dataclass(frozen=True, slots=True)
class BaselineSnapshot:
    """已发布 Ability 版本中目标 Skill 成员的只读基线。"""

    version_id: str
    digest: str
    member: str
    text: bytes


class BaselineReader(Protocol):
    """读取已发布基线快照的只读端口（Core `ability_snapshot_open/read`）。"""

    async def read_baseline(self, *, version_id: str, digest: str, member: str) -> BaselineSnapshot:
        """读取目标成员的精确字节。"""
        ...


class UnavailableBaselineReader:
    """Core 快照读取尚未接入时的默认实现。"""

    async def read_baseline(self, *, version_id: str, digest: str, member: str) -> BaselineSnapshot:
        """报告 Core 快照端口不可用，不读取本地文件冒充基线。"""
        del version_id, digest, member
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Core Ability 基线快照接口尚未接入")


@dataclass(frozen=True, slots=True)
class StageRequest:
    """提交给 Core 暂存端口的候选变更请求。"""

    request_key: str
    candidate_id: str
    run_id: str
    baseline_version_id: str
    baseline_digest: str
    target_member: str
    original: bytes
    patched: bytes
    patched_sha256: str
    draft: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StagedCandidate:
    """Core 不可变暂存成功后的候选身份。"""

    candidate_id: str
    digest: str
    changed_paths: tuple[str, ...]
    baseline_version_id: str
    baseline_digest: str


class CandidateStager(Protocol):
    """Core 候选暂存端口；真实实现需完成分块上传、finish 与摘要核对。"""

    async def stage(self, request: StageRequest) -> StagedCandidate:
        """把物化后的候选提交到 Core 并返回不可变身份。"""
        ...


class UnavailableCandidateStager:
    """Core 暂存动作尚未接入时的默认实现。"""

    async def stage(self, request: StageRequest) -> StagedCandidate:
        """明确报告 Core 暂存端口不可用。"""
        del request
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Core 候选暂存接口尚未接入")


@dataclass(frozen=True, slots=True)
class QualityInspection:
    """Quality 检查的提交/查询结果。"""

    inspection_id: str
    status: str
    report: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None


class QualityChecker(Protocol):
    """Quality 检查端口，经 Kernel 绑定调用而非直读质检数据库。"""

    async def submit(
        self, *, submit_key: str, subject: dict[str, str], policy_id: str
    ) -> QualityInspection:
        """提交一次独立质检。"""
        ...

    async def get(self, inspection_id: str) -> QualityInspection:
        """查询质检进度或终态报告。"""
        ...

    async def cancel(self, inspection_id: str) -> None:
        """尽力取消一次未终态质检。"""
        ...


class UnavailableQualityChecker:
    """Quality 服务尚未接入时的默认实现。"""

    async def submit(
        self, *, submit_key: str, subject: dict[str, str], policy_id: str
    ) -> QualityInspection:
        """明确报告 Quality 端口不可用。"""
        del submit_key, subject, policy_id
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Quality 质检端口尚未接入")

    async def get(self, inspection_id: str) -> QualityInspection:
        """明确报告 Quality 端口不可用。"""
        del inspection_id
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Quality 质检端口尚未接入")

    async def cancel(self, inspection_id: str) -> None:
        """未接入时取消失败即明确报告不可用。"""
        del inspection_id
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Quality 质检端口尚未接入")


@dataclass(frozen=True, slots=True)
class ModelReceipt:
    """模型提交回执。"""

    invocation_id: str
    status: str


@dataclass(frozen=True, slots=True)
class ModelResult:
    """模型调用查询结果。"""

    status: str
    output_text: str | None = None
    error_code: str | None = None


class ModelExecutor(Protocol):
    """平台受管模型执行端口（GAP-MODEL-01）；调用方不直接持有模型密钥。"""

    async def submit(self, *, client_request_key: str, request: dict[str, Any]) -> ModelReceipt:
        """提交一次短异步模型调用。"""
        ...

    async def get(self, invocation_id: str) -> ModelResult:
        """查询模型调用结果。"""
        ...

    async def cancel(self, invocation_id: str) -> None:
        """尽力取消模型调用。"""
        ...

    async def lookup(self, client_request_key: str) -> ModelResult | None:
        """按提交键查找结果以消解未知。"""
        ...


class UnavailableModelExecutor:
    """受管模型执行尚未接入时的默认实现。"""

    async def submit(self, *, client_request_key: str, request: dict[str, Any]) -> ModelReceipt:
        """明确报告模型端口不可用，由 Assisted 策略按设计降级。"""
        del client_request_key, request
        raise PortUnavailable("MODEL_UNAVAILABLE", "受管模型执行端口尚未接入", retryable=True)

    async def get(self, invocation_id: str) -> ModelResult:
        """明确报告模型端口不可用。"""
        del invocation_id
        raise PortUnavailable("MODEL_UNAVAILABLE", "受管模型执行端口尚未接入", retryable=True)

    async def cancel(self, invocation_id: str) -> None:
        """明确报告模型端口不可用。"""
        del invocation_id
        raise PortUnavailable("MODEL_UNAVAILABLE", "受管模型执行端口尚未接入", retryable=True)

    async def lookup(self, client_request_key: str) -> ModelResult | None:
        """明确报告模型端口不可用。"""
        del client_request_key
        raise PortUnavailable("MODEL_UNAVAILABLE", "受管模型执行端口尚未接入", retryable=True)


@dataclass(frozen=True, slots=True)
class PromotionResult:
    """Core 不可变发布（promote）的返回结果。"""

    status: str
    promotion_id: str | None = None
    version_id: str | None = None
    version_label: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False


class CandidatePublisher(Protocol):
    """Core 发布端口：只创建不可变版本，不安装、不激活、不改绑定。"""

    async def promote(
        self, *, candidate_id: str, expected_digest: str, idempotency_key: str
    ) -> PromotionResult:
        """按稳定 promote_key 请求发布一个已暂存候选。"""
        ...

    async def get_promotion(self, *, idempotency_key: str) -> PromotionResult:
        """按 promote_key 查询已提交的发布结果。"""
        ...


class UnavailableCandidatePublisher:
    """Core 发布动作尚未接入时的默认实现。"""

    async def promote(
        self, *, candidate_id: str, expected_digest: str, idempotency_key: str
    ) -> PromotionResult:
        """明确报告 Core 发布端口不可用，不伪造已发布。"""
        del candidate_id, expected_digest, idempotency_key
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Core 候选发布接口尚未接入")

    async def get_promotion(self, *, idempotency_key: str) -> PromotionResult:
        """明确报告 Core 发布查询端口不可用。"""
        del idempotency_key
        raise PortUnavailable("DEPENDENCY_UNAVAILABLE", "Core 候选发布查询接口尚未接入")
