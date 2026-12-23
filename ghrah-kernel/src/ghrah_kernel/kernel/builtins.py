# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""内置方案按名称和动作分派。只有装配入口接触完整内核。"""

import asyncio
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from inspect import isawaitable
from typing import TYPE_CHECKING

from ..abi import ABI_ENTRIES
from ..direct_download import TRANSPORT
from ..mapping_contract import MAX_MAPPING_BYTES
from ..payloads import encode_payload
from ..process_reconciliation import EXIT_ACK
from .builtin_contract import Rejected, decode, fields, milliseconds, text
from .snapshots import snapshot
from .tables import Handle, Session

if TYPE_CHECKING:
    from .runtime import Kernel


@dataclass(frozen=True, slots=True)
class Action:
    """动作只绑定所需操作，参数由内核解码，外部输入不能指定调用目标。"""

    run: Callable[[dict, Session, Handle], dict | Awaitable[dict]]
    effectful: bool = False


def _plain(run: Callable[[dict], dict | Awaitable[dict]], *, effectful: bool = False) -> Action:
    """无须会话的操作只收到参数。"""
    return Action(lambda args, _session, _source: run(args), effectful)


def _session(run: Callable[[dict, Session], dict], *, effectful: bool = False) -> Action:
    """会话操作无须持有调用来源句柄。"""
    return Action(lambda args, session, _source: run(args, session), effectful)


def _spawn(spawn: Callable[..., Awaitable[dict]], args: dict) -> Awaitable[dict]:
    fields(args, "service_key", "kind", "spawn_key", optional=("fixture", "entry_key"))
    # 早期请求省略可选项，Python SDK 还会显式发送 entry_key=null。
    entry = args.get("entry_key")
    return spawn(
        service_key=text(args["service_key"]),
        kind=text(args["kind"]),
        spawn_key=text(args["spawn_key"]),
        fixture=text(args.get("fixture", "normal")),
        entry_key=None if entry is None else text(entry),
    )


def _domain(
    operation: Callable, *, effectful: bool = False, maximum_ms: int | None = None
) -> Action:
    def run(args: dict) -> dict | Awaitable[dict]:
        fields(args, "domain", optional=("timeout_ms",) if maximum_ms is not None else ())
        domain = text(args["domain"])
        if maximum_ms is None or "timeout_ms" not in args:
            return operation(domain)
        return operation(domain, milliseconds(args["timeout_ms"], maximum_ms))

    return _plain(run, effectful=effectful)


def _policy(acknowledge: Callable[[dict], dict], args: dict) -> dict:
    fields(args, "invocation_id", "domain_id", "decision")
    text(args["invocation_id"])
    text(args["domain_id"])
    if args["decision"] not in ("keep", "kill", "stale"):
        raise Rejected("未知策略回执")
    return acknowledge(args)


def _confirm(acknowledge: Callable[[Session, dict], dict], args: dict, session: Session) -> dict:
    fields(args, "service_key", "spawn_key", "domain_id")
    for value in args.values():
        text(value)
    return acknowledge(session, args)


def _system(
    read: Callable[[], dict],
    capabilities: Callable[[Session], dict],
    args: dict,
    session: Session,
) -> dict:
    fields(args)
    result = {**read(), "implemented_abi": list(ABI_ENTRIES)}
    if mappings := capabilities(session):
        result.update(mapping_max_bytes=MAX_MAPPING_BYTES, **mappings)
    return result


def _now(args: dict) -> dict:
    fields(args)
    return {"monotonic": asyncio.get_running_loop().time()}


def _create(create: Callable[[int], dict], args: dict) -> dict:
    fields(args, "milliseconds")
    return create(milliseconds(args["milliseconds"], 3000))


def _cancel(cancel: Callable[[str], dict], args: dict) -> dict:
    fields(args, "handle")
    return cancel(text(args["handle"]))


def bind_actions(kernel: Kernel) -> dict[str, dict[str, Action]]:
    """用同一份绑定生成方案动作集及执行入口，不向处理器传入整个内核。"""
    proc = kernel.processes
    capabilities = kernel.mappings.capabilities
    version = kernel.version

    def info() -> dict:
        return {
            "kernel_pid": os.getpid(),
            "version": version,
            "channel_transports": [TRANSPORT] if sys.platform == "linux" else [],
        }

    read = kernel.supervision_facts
    create = kernel.events.create_timer
    cancel = kernel.events.cancel_timer
    return {
        "kernel.proc": {
            "spawn": _plain(partial(_spawn, proc.spawn), effectful=True),
            "status": _domain(proc.status),
            "wait": _domain(proc.wait, maximum_ms=1000),
            "drain": _domain(proc.drain, effectful=True, maximum_ms=500),
            "kill": _domain(proc.kill, effectful=True),
            "retire": _domain(proc.retire, effectful=True),
            "snapshot": _session(lambda args, session: snapshot(read, session, args)),
            "ack_policy": _plain(partial(_policy, kernel.calls.acknowledge_policy), effectful=True),
            "ack_exit": _session(partial(_confirm, proc.acknowledge_exit), effectful=True),
        },
        "kernel.sys": {
            "info": _session(partial(_system, info, capabilities)),
            "stats": _session(partial(_system, kernel.stats, capabilities)),
        },
        "kernel.time": {
            "now": _plain(_now),
            "create_timer": Action(
                lambda args, session, source: _create(partial(create, session, source), args),
                effectful=True,
            ),
            "cancel_timer": _session(
                lambda args, session: _cancel(partial(cancel, session), args),
                effectful=True,
            ),
        },
    }


async def invoke_builtin(
    kernel: Kernel,
    session: Session,
    scheme: str,
    action: str,
    payload: bytes | None,
    source: Handle,
) -> tuple[bytes, str]:
    """权限与协商先于参数解码。只在内置方案边界解释正文。"""
    if scheme == "kernel.proc" and (
        session.role != "bootstrap"
        or not session.active
        or (action == "ack_exit" and session.hello.get(EXIT_ACK) is not True)
    ):
        raise Rejected("无系统管理资格", code="ACCESS_DENIED")
    entry = kernel.builtins.get(scheme, {}).get(action)
    if entry is None:
        raise Rejected("未知内置动作", code="NOT_SUPPORTED")
    result = entry.run(decode(payload), session, source)
    if isawaitable(result):
        result = await result
    effect = "PROVIDER_REPORTED_EFFECT" if entry.effectful else "PROVIDER_REPORTED_NO_EFFECT"
    return encode_payload(result), effect
