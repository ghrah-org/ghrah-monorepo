# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""本次 boot 的内存记录与不可复活的实例身份。"""

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..protocol import ErrorRecord
from ..wire import MAX_MESSAGE_BYTES

if TYPE_CHECKING:
    from ..windows_process import WindowsProcess
    from .peer import ProviderPeer
    from .rpc_requests import Upload
    from .rpc_results import Frozen
    from .snapshots import FrozenSnapshot


class KernelFault(Exception):  # noqa: N818
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass
class Domain:
    domain_id: str
    service_key: str
    kind: str
    process: asyncio.subprocess.Process | WindowsProcess
    peer: ProviderPeer
    state: str = "starting"
    exit_code: int | None = None
    reaped: bool = False
    expected_stop: bool = False
    schemes: dict[str, str] = field(default_factory=dict)
    registration: tuple | None = None
    monitor: asyncio.Task | None = None
    fixture: str = "normal"
    spawn_key: str = ""
    forced: bool = False
    entry_key: str = ""

    def snapshot(self) -> dict:
        return {
            "domain_id": self.domain_id,
            "service_key": self.service_key,
            "kind": self.kind,
            "pid": self.process.pid,
            "state": self.state,
            "exit_code": self.exit_code,
            "reaped": self.reaped,
            "schemes": dict(self.schemes),
            "expected_stop": self.expected_stop,
            "forced": self.forced,
            "fixture": self.fixture,
            "spawn_key": self.spawn_key,
            "entry_key": self.entry_key,
        }


@dataclass(frozen=True, slots=True)
class ExitedDomain:
    """保留本次开机的去重与退出证据，不引用进程、端点、任务或登记回执。"""

    domain_id: str
    service_key: str
    spawn_key: str
    kind: str
    fixture: str
    entry_key: str
    pid: int
    state: str
    exit_code: int
    expected_stop: bool
    forced: bool
    reaped = True

    @classmethod
    def from_domain(cls, domain: Domain) -> ExitedDomain:
        """仅压缩已取得进程等待结果的域。"""
        if not domain.reaped or type(domain.exit_code) is not int:
            raise KernelFault("EXIT_BUSY", "尚未确认进程退出")
        return cls(
            domain.domain_id,
            domain.service_key,
            domain.spawn_key,
            domain.kind,
            domain.fixture,
            domain.entry_key,
            domain.process.pid,
            domain.state,
            domain.exit_code,
            domain.expected_stop,
            domain.forced,
        )

    def snapshot(self) -> dict:
        """旧查询仍能核对终态，已退役实例不再提供方案。"""
        return {
            "domain_id": self.domain_id,
            "service_key": self.service_key,
            "spawn_key": self.spawn_key,
            "kind": self.kind,
            "fixture": self.fixture,
            "entry_key": self.entry_key,
            "pid": self.pid,
            "state": self.state,
            "exit_code": self.exit_code,
            "expected_stop": self.expected_stop,
            "forced": self.forced,
            "reaped": True,
            "schemes": {},
        }


@dataclass
class Scheme:
    scheme_id: str
    domain_id: str | None
    name: str
    contract: str
    actions: frozenset[str]
    mapping_actions: frozenset[str] = frozenset()
    payload_actions: dict[str, list[str]] = field(default_factory=dict)
    result_mapping: bool = False
    request_mapping: bool = False


@dataclass
class ObjectRecord:
    object_id: str
    scheme_id: str
    provider_object_id: str
    refs: int = 0
    pins: int = 0
    root: bool = False
    invoke_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    kind: str = "resource"


@dataclass
class Handle:
    handle_id: str
    object_id: str
    actions: frozenset[str]
    owner_id: str = ""
    basis: tuple[str, str, int] | None = None
    parent: str | None = None
    expiry: float = float("inf")
    transfer_kind: str = "none"
    allowlist: frozenset[str] = frozenset()
    depth_left: int = 0
    can_open: bool = False
    revoked_at: int | None = None
    live_ref: bool = True
    kind: str = "resource"


@dataclass
class Session:
    session_id: str
    role: str
    domain_id: str | None
    handles: dict[str, Handle] = field(default_factory=dict)
    active: bool = True
    hello: dict = field(default_factory=dict)
    principal: str = ""
    accept_transfers: bool = False
    events: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=8))
    waiting_events: bool = False
    accept_channels: bool = False
    supervision: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=32))
    supervision_gap: bool = False
    waiting_supervision: bool = False
    resolution_scope: str | None = None
    invocation_records: int = 0
    frame_limit: int = MAX_MESSAGE_BYTES
    snapshot_views: dict[str, FrozenSnapshot] = field(default_factory=dict)

    def deactivate(self) -> None:
        """断开与系统停机都立即释放本会话的监督视图及到期定时器。"""
        self.active = False
        for view in self.snapshot_views.values():
            view.expiry.cancel()
        self.snapshot_views.clear()


@dataclass
class Invocation:
    invocation_id: str
    owner: Session
    object_id: str
    action: str
    payload: bytes | None
    task: asyncio.Task | None = None
    state: str = "QUEUED"
    dispatched: bool = False
    # 子调用号和是否已有单项 wait 接管受理时的声明。
    waiting_for: tuple[str, bool] | None = None
    cycle: bool = False
    effect: str = "NOT_DISPATCHED"
    result: bytes | None = None
    error: ErrorRecord | None = None
    observed: bool = True
    source: str = ""
    deadline: float | None = None
    terminal: asyncio.Event = field(default_factory=asyncio.Event)
    interrupted: asyncio.Event = field(default_factory=asyncio.Event)
    stop_reason: str | None = None
    policy_action_required: bool = False
    frozen: Frozen | None = None
    result_fault: str | None = None
    upload: Upload | None = None
