"""质检经 Kernel 读取 Core 只读快照的真实适配器与运行时装配测试。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ghrah_kernel.client import RemoteError
from ghrah_kernel.protocol import ErrorRecord
from ghrah_quality.domain.models import SubjectRef, sha256_digest
from ghrah_quality.ports import SnapshotError
from ghrah_quality.runtime.bootstrap import QualityRuntimeConfig, build_runtime
from ghrah_quality.runtime.core_ports import KernelSnapshotReader

RAW = (
    "---\nname: refund\ndescription: "
    "处理退款申请时核对订单与政策，给出清晰、可执行且有边界和停止条件的客服回复流程。"
    "\n---\n# Flow\n\n1. Check.\n2. Reply.\n"
).encode()
PATH = "skills/refund/SKILL.md"
DIGEST = sha256_digest({"skill": "refund", "revision": 1})
SUBJECT = SubjectRef("ability_version", "ver_1", DIGEST)
FILE_DIGEST = "sha256:" + hashlib.sha256(RAW).hexdigest()


class FakeCaller:
    """记录 Kernel 动作与句柄释放的最小假 Caller。"""

    def __init__(self, outcomes: dict[str, Any]):
        self.outcomes = outcomes
        self.opened: list[tuple[str, list[str] | None]] = []
        self.calls: list[tuple[str, str, Any]] = []
        self.closed: list[str] = []

    async def open_receipt(self, path: str, *, actions: list[str] | None = None) -> dict[str, Any]:
        self.opened.append((path, actions))
        return {"handle_id": "handle-1"}

    async def call(self, handle: str, action: str, arguments: Any) -> Any:
        self.calls.append((handle, action, arguments))
        outcome = self.outcomes[action]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(arguments)
        return deepcopy(outcome)

    async def close(self, handle: str) -> dict[str, Any]:
        self.closed.append(handle)
        return {}


def _opened(**overrides: Any) -> dict[str, Any]:
    view = {
        "snapshot_id": "snap-1",
        "subject": SUBJECT.to_dict(),
        "entries": [{"path": PATH, "sha256": FILE_DIGEST, "size": len(RAW)}],
        "digest_algorithm": "sha256",
    }
    view.update(overrides)
    return view


def _entry(data: bytes = RAW) -> dict[str, Any]:
    return {
        "path": PATH,
        "sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "data_base64": base64.b64encode(data).decode("ascii"),
    }


def _page(
    entries: list[dict[str, Any]], *, complete: bool, cursor: str | None = None
) -> dict[str, Any]:
    return {
        "subject": SUBJECT.to_dict(),
        "entries": entries,
        "next_cursor": cursor,
        "complete": complete,
    }


def _reader(outcomes: dict[str, Any]) -> tuple[KernelSnapshotReader, FakeCaller]:
    caller = FakeCaller(outcomes)
    return KernelSnapshotReader(caller, path="/scheme/ability/default"), caller


def test_reader_pages_and_converts_core_digest_for_quality() -> None:
    """完整分页回执转换为质检视图，文件摘要去掉算法前缀、规范码保持一致。"""
    extra = b"print('ignored')\n"
    extra_entry = {
        "path": "scripts/ignored.py",
        "sha256": "sha256:" + hashlib.sha256(extra).hexdigest(),
        "size": len(extra),
        "data_base64": base64.b64encode(extra).decode("ascii"),
    }

    def read(arguments: Any) -> dict[str, Any]:
        if "cursor" not in arguments:
            assert arguments == {"snapshot_id": "snap-1", "max_bytes": 1048576}
            return _page([extra_entry], complete=False, cursor="1")
        assert arguments == {"snapshot_id": "snap-1", "max_bytes": 1048576, "cursor": "1"}
        return _page([_entry()], complete=True)

    reader, caller = _reader({"ability_snapshot_open": _opened(), "ability_snapshot_read": read})
    view = asyncio.run(reader.open(SUBJECT))
    assert view.subject == SUBJECT
    assert view.canonical_digest == DIGEST
    assert [(entry.path, entry.sha256, entry.data) for entry in view.entries] == [
        ("scripts/ignored.py", hashlib.sha256(extra).hexdigest(), extra),
        (PATH, hashlib.sha256(RAW).hexdigest(), RAW),
    ]
    assert caller.opened == [
        ("/scheme/ability/default", ["ability_snapshot_open"]),
        ("/scheme/ability/default", ["ability_snapshot_read"]),
        ("/scheme/ability/default", ["ability_snapshot_read"]),
    ]
    assert caller.closed == ["handle-1", "handle-1", "handle-1"]


@pytest.mark.parametrize(
    ("outcomes", "code", "retryable"),
    [
        (
            {"ability_snapshot_open": RemoteError(ErrorRecord("NOT_FOUND", "版本不存在"))},
            "NOT_FOUND",
            False,
        ),
        (
            {"ability_snapshot_open": RemoteError(ErrorRecord("BUSY", "权威库正忙"))},
            "BUSY",
            True,
        ),
        (
            {
                "ability_snapshot_open": RemoteError(
                    ErrorRecord("SNAPSHOT_UNAVAILABLE", "租约暂不可用")
                )
            },
            "SNAPSHOT_UNAVAILABLE",
            True,
        ),
        ({"ability_snapshot_open": TimeoutError("timeout")}, "DEPENDENCY_UNAVAILABLE", True),
    ],
)
def test_reader_normalizes_remote_failures(
    outcomes: dict[str, Any], code: str, retryable: bool
) -> None:
    """权限、缺失等确定性拒绝不重试；忙碌、超时与租约暂不可用保持可重试。"""
    reader, caller = _reader(outcomes)
    with pytest.raises(SnapshotError) as captured:
        asyncio.run(reader.open(SUBJECT))
    assert (captured.value.code, captured.value.retryable) == (code, retryable)
    assert caller.closed == ["handle-1"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"opened": _opened(subject={**SUBJECT.to_dict(), "digest": "sha256:" + "0" * 64})},
        {"opened": _opened(snapshot_id="")},
        {"entry": {**_entry(), "sha256": "sha256:" + "0" * 64}},
        {"entry": {**_entry(), "size": len(RAW) + 1}},
        {"entry": {**_entry(), "data_base64": "not-base64!"}},
        {"entry": {**_entry(), "path": "../escape.py"}},
        {"page": {**_page([_entry()], complete=True), "subject": None}},
        {"page": {**_page([_entry()], complete=True), "complete": False, "next_cursor": None}},
        {"page": {**_page([_entry()], complete=False, cursor="1")}},
    ],
)
def test_reader_rejects_mismatched_or_malformed_snapshot(overrides: dict[str, Any]) -> None:
    """身份、摘要、大小、编码、路径或分页不符时明确失败，不返回部分快照。"""
    page = _page([_entry()], complete=True)
    if "entry" in overrides:
        page["entries"] = [overrides["entry"]]
    if "page" in overrides:
        page = overrides["page"]
    outcomes = {
        "ability_snapshot_open": overrides.get("opened", _opened()),
        "ability_snapshot_read": page,
    }
    reader, caller = _reader(outcomes)
    with pytest.raises(SnapshotError) as captured:
        asyncio.run(reader.open(SUBJECT))
    assert captured.value.code == "SNAPSHOT_PROTOCOL_INVALID"
    assert captured.value.retryable is False
    assert len(caller.closed) == len(caller.calls)


def test_reader_accepts_candidate_subject_and_runtime_wires_it(tmp_path: Path) -> None:
    """暂存候选同样可按固定摘要读取；配置 core_binding 接入真实适配器并可显式覆盖。"""
    candidate = SubjectRef("ability_candidate", "cand_1", sha256_digest({"candidate": 1}))
    opened = _opened(subject=candidate.to_dict())
    page = _page([_entry()], complete=True)
    page["subject"] = candidate.to_dict()
    reader, _ = _reader({"ability_snapshot_open": opened, "ability_snapshot_read": page})
    assert asyncio.run(reader.open(candidate)).subject == candidate

    with pytest.raises(ValueError, match="Caller"):
        KernelSnapshotReader(None, path="/scheme/ability/default")
    for path in ("", "scheme", "/bad path", "/trailing "):
        with pytest.raises(ValueError, match="资源路径"):
            KernelSnapshotReader(object(), path=path)  # type: ignore[arg-type]
    base = {"quality_db": str(tmp_path / "quality.sqlite3")}
    for invalid in ("scheme", "/bad path", 7):
        with pytest.raises(ValueError, match="core_binding"):
            QualityRuntimeConfig.from_mapping({**base, "core_binding": invalid})
    config = QualityRuntimeConfig.from_mapping({**base, "core_binding": "/core"})
    assert config.core_binding == "/core"
    worker = SimpleNamespace(
        endpoint=object(), enrollment="e", caller=FakeCaller({}), configuration=base
    )
    runtime = build_runtime(worker, {**base, "core_binding": "/core"})
    assert isinstance(runtime.service.snapshots, KernelSnapshotReader)
    assert runtime.worker.snapshots is runtime.service.snapshots
    explicit = SimpleNamespace(open=lambda subject: None)
    override_db = {"quality_db": str(tmp_path / "override.sqlite3")}
    overridden = build_runtime(worker, {**override_db, "core_binding": "/core"}, snapshots=explicit)
    assert overridden.worker.snapshots is explicit
    callerless = SimpleNamespace(endpoint=object(), enrollment="e", caller=None, configuration=base)
    callerless_db = {"quality_db": str(tmp_path / "callerless.sqlite3")}
    with pytest.raises(ValueError, match="Caller"):
        build_runtime(callerless, {**callerless_db, "core_binding": "/core"})


def test_runtime_worker_awaits_real_core_snapshot_adapter(tmp_path: Path) -> None:
    """真实异步适配器经 Worker 完成一次结构质检，返回通过报告而非依赖不可用。"""
    outcomes = {
        "ability_snapshot_open": _opened(),
        "ability_snapshot_read": _page([_entry()], complete=True),
    }
    caller = FakeCaller(outcomes)
    base = {"quality_db": str(tmp_path / "quality.sqlite3")}
    worker = SimpleNamespace(endpoint=object(), enrollment="e", caller=caller, configuration=base)
    runtime = build_runtime(worker, {**base, "core_binding": "/scheme/ability/default"})

    async def exercise() -> dict[str, Any]:
        submitted = await runtime.provider.invoke_handler(
            None,
            "inspection_submit",
            {
                "idempotency_key": "core_runtime_0001",
                "subject": SUBJECT.to_dict(),
                "policy_id": "structure.v1",
            },
        )
        assert submitted.value["created"] is True
        assert await runtime.worker.run_once() is True
        result = await runtime.provider.invoke_handler(
            None, "inspection_get", {"inspection_id": submitted.value["inspection_id"]}
        )
        return result.value

    view = asyncio.run(exercise())
    assert view["status"] == "succeeded"
    assert view["verdict"] == "pass"
    assert view["report"]["coverage"]["evaluated_members"] == [PATH]
    assert [name for _, name, _ in caller.calls] == [
        "ability_snapshot_open",
        "ability_snapshot_read",
    ]
    assert caller.closed == ["handle-1", "handle-1"]
