"""运行时测试用的内存 fake 端口：不联网、不落外部事实，只模拟 Core/Quality 契约。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ghrah_evolution.domain.models import sha256_digest, utc_timestamp
from ghrah_evolution.domain.policies import TRUSTED_QUALITY_POLICIES, TRUSTED_QUALITY_RULES
from ghrah_evolution.ports import (
    BaselineSnapshot,
    EvidencePage,
    PromotionResult,
    QualityInspection,
    StagedCandidate,
    StageRequest,
)

MEMBER = "skills/demo-skill/SKILL.md"
VERSION_ID = "ability-version-001"
FIXED_NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


class FixedClock:
    """可前移的固定时钟，避免测试依赖真实时间。"""

    def __init__(self, now: datetime = FIXED_NOW):
        self.current = now

    def now(self) -> datetime:
        """返回当前测试时间。"""
        return self.current

    def advance(self, **kwargs: float) -> None:
        """按 timedelta 参数前移时钟。"""
        self.current = self.current + timedelta(**kwargs)


class FixedIds:
    """确定性顺序 ID 生成器，便于断言。"""

    def __init__(self, prefix: str = "id"):
        self.prefix = prefix
        self.count = 0

    def new_id(self) -> str:
        """生成下一个唯一 ID。"""
        self.count += 1
        return f"{self.prefix}-{self.count:06d}"


def baseline_text() -> bytes:
    """返回可被 materialize 接受的保守基线 Skill 文本。"""
    return (
        b"---\n"
        b"name: demo-skill\n"
        b"description: Demo baseline skill.\n"
        b"---\n"
        b"\n"
        b"# Demo Skill\n"
        b"\n"
        b"Read the repository files before answering.\n"
    )


def evidence_items() -> list[dict[str, Any]]:
    """返回一组脱敏后能抽取出一条目标用户纠正的固定证据。"""
    return [
        {
            "seq": 1,
            "kind": "message",
            "role": "assistant",
            "turn_id": "turn-1",
            "text": "我会先猜测答案，示例密钥 sk-abcdefghijklmnopqrstuvwx 随后验证。",
            "applied_members": [
                {
                    "ability_version_id": VERSION_ID,
                    "digest": BASELINE_DIGEST,
                    "member": MEMBER,
                }
            ],
        },
        {
            "seq": 2,
            "kind": "message",
            "role": "user",
            "turn_id": "turn-2",
            "text": "以后不要猜测，必须先阅读相关文件再回答。",
        },
    ]


BASELINE_TEXT = baseline_text()
BASELINE_DIGEST = sha256_digest({"baseline": BASELINE_TEXT.decode("utf-8")})


class FakeEvidence:
    """固定证据只读 fake，可注入分页回调模拟协作式取消。"""

    def __init__(self, items: list[dict[str, Any]], on_read: Any = None):
        self.items = items
        self.on_read = on_read
        self.calls: list[dict[str, Any]] = []

    async def read(self, source: dict[str, Any], *, cursor: str | None, limit: int) -> EvidencePage:
        """返回全部证据；不访问网络。"""
        self.calls.append({"source": source, "cursor": cursor, "limit": limit})
        if self.on_read is not None:
            self.on_read()
        return EvidencePage(items=tuple(self.items), next_cursor=None, complete=True)


class FakeBaseline:
    """固定基线快照 fake。"""

    def __init__(self, *, text: bytes = BASELINE_TEXT, version_id: str = VERSION_ID):
        self.text = text
        self.version_id = version_id
        self.calls: list[dict[str, Any]] = []

    async def read_baseline(self, *, version_id: str, digest: str, member: str) -> BaselineSnapshot:
        """返回与运行固定目标一致的基线。"""
        self.calls.append({"version_id": version_id, "digest": digest, "member": member})
        return BaselineSnapshot(
            version_id=self.version_id, digest=BASELINE_DIGEST, member=MEMBER, text=self.text
        )


class FakeStager:
    """模拟 Core 暂存端口的不可变候选返回。"""

    def __init__(self, *, candidate_id: str = "core-candidate-1"):
        self.candidate_id = candidate_id
        self.requests: list[StageRequest] = []
        self.digest = sha256_digest({"staged": candidate_id})

    async def stage(self, request: StageRequest) -> StagedCandidate:
        """记录请求并返回合法暂存身份。"""
        self.requests.append(request)
        return StagedCandidate(
            candidate_id=self.candidate_id,
            digest=self.digest,
            changed_paths=(request.target_member,),
            baseline_version_id=request.baseline_version_id,
            baseline_digest=request.baseline_digest,
        )


class FakeQuality:
    """两阶段 Quality fake：提交后 pending，轮询返回 pass 报告。"""

    def __init__(
        self,
        *,
        verdict: str = "pass",
        include_policy: bool = True,
        created_at: str = "2026-01-01T11:59:00Z",
        expires_at: str = "2026-01-01T13:00:00Z",
    ):
        self.verdict = verdict
        self.include_policy = include_policy
        self.created_at = created_at
        self.expires_at = expires_at
        self.submits: list[dict[str, Any]] = []
        self.gets: list[str] = []
        self._subject: dict[str, str] | None = None
        self._policy_id = "structure.v1"

    async def submit(
        self, *, submit_key: str, subject: dict[str, str], policy_id: str
    ) -> QualityInspection:
        """记录提交并返回待轮询状态。"""
        self.submits.append({"submit_key": submit_key, "subject": subject, "policy_id": policy_id})
        self._subject = dict(subject)
        self._policy_id = policy_id
        return QualityInspection(inspection_id="inspection-1", status="pending")

    async def get(self, inspection_id: str) -> QualityInspection:
        """第二次查询返回已完成的报告。"""
        self.gets.append(inspection_id)
        assert self._subject is not None
        policy = self._policy_id
        content: dict[str, Any] = {
            "report_id": "report-1",
            "subject": self._subject,
            "verdict": self.verdict,
            "coverage": {
                "declared_scope": "skill_text",
                "complete_for_scope": True,
                "evaluated_members": [MEMBER],
            },
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "summary": "fake quality pass",
        }
        if self.include_policy:
            content["policy"] = {
                "id": policy,
                "version": 1,
                "policy_digest": TRUSTED_QUALITY_POLICIES[(policy, 1)],
                "rules_digest": TRUSTED_QUALITY_RULES[policy],
            }
        report = {**content, "report_digest": sha256_digest(content)}
        return QualityInspection(inspection_id=inspection_id, status="passed", report=report)

    async def cancel(self, inspection_id: str) -> None:
        """记录取消请求。"""
        del inspection_id


class FakePublisher:
    """模拟 Core promote，记录稳定 promote_key 与候选身份。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    async def promote(
        self, *, candidate_id: str, expected_digest: str, idempotency_key: str
    ) -> PromotionResult:
        """返回已发布结果而不访问 Core。"""
        self.calls.append(
            {
                "candidate_id": candidate_id,
                "expected_digest": expected_digest,
                "idempotency_key": idempotency_key,
            }
        )
        return PromotionResult(
            status="published",
            promotion_id="promotion-1",
            version_id="ability-version-002",
            version_label="v2",
        )

    async def get_promotion(self, *, idempotency_key: str) -> PromotionResult:
        """返回与 promote 相同的结果。"""
        return PromotionResult(
            status="published",
            promotion_id="promotion-1",
            version_id="ability-version-002",
            version_label="v2",
        )


def submit_payload(
    key: str = "submit-key-0001", policy_id: str = "deterministic.v1"
) -> dict[str, Any]:
    """返回 run_submit 的合法请求体。"""
    return {
        "idempotency_key": key,
        "policy_id": policy_id,
        "source": {
            "project_id": "project-1",
            "agent_id": "agent-1",
            "branch_id": "branch-1",
            "execution_generation": 3,
            "through_turn_id": "turn-2",
        },
        "target": {
            "kind": "ability_version",
            "id": VERSION_ID,
            "digest": BASELINE_DIGEST,
            "member": MEMBER,
        },
    }


def now_text() -> str:
    """返回固定时钟的 RFC3339 文本。"""
    return utc_timestamp(FIXED_NOW)
