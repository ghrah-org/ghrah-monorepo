# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按受信会话、方案与实际句柄计算普通 RPC 下游内联预算。"""

from typing import TYPE_CHECKING

from ..context import ProviderContext
from ..mapping_contract import local_backend
from ..protocol import Envelope, encode_envelope
from ..rpc_payload import MAX_SEQUENCE, RPC_PAYLOAD, VERSION, compatible, directions, inline_budget
from .tables import Domain, Handle, Invocation, KernelFault, ObjectRecord, Scheme, Session

if TYPE_CHECKING:
    from .mappings import Mappings
    from .runtime import Kernel

STOP_MESSAGE = "调用停止，效果以证据字段为准"
_MAX_INVOCATION = f"invocation:{MAX_SEQUENCE}"


def extensions(
    mappings: Mappings,
    session: Session,
    reader: object,
    payload: object,
    results: object,
    requests: object = False,
) -> dict:
    """旧预算端点不会收到结果引用。只接受同一安装代的显式读取声明。"""
    capabilities = mappings.negotiate(session, reader)
    capabilities.update(negotiate(mappings, session, payload))
    selected = capabilities.get(RPC_PAYLOAD)
    if selected and "shared_mapping" in capabilities:
        for name, enabled in (("request", requests), ("result", results)):
            if enabled is True and name in selected["directions"]:
                selected["mapped_directions"].append(name)
    return capabilities


def negotiate(mappings: Mappings, session: Session, offered: object) -> dict:
    """预算能力只对本安装代中明确参与协商的受管端点可用。"""
    if offered is ...:
        return {}
    try:
        if not compatible(offered, "caller", "directions"):
            return {}
        wanted = directions(offered["directions"])
    except ValueError as exc:
        raise KernelFault("INVALID_ARGUMENT", str(exc)) from exc
    if (
        not mappings.shared_enabled
        or session.domain_id is None
        or mappings.policy.state != "enabled"
    ):
        return {}
    return {
        RPC_PAYLOAD: {
            "version": VERSION,
            "backend": local_backend(),
            "admission_generation": mappings.policy.start().identifier,
            "directions": wanted,
            "mapped_directions": [],
        }
    }


def active(kernel: Kernel, session: Session) -> dict | None:
    """每次核对当前接纳代。会话旧声明不能跨越停用和重新启用。"""
    selected = session.hello.get(RPC_PAYLOAD)
    if not selected or not session.active:
        return None
    policy = kernel.mappings.policy
    if policy.state != "enabled" or policy.start().identifier != selected["admission_generation"]:
        return None
    return selected


def result_budget(invocation_id: str, limit: int) -> int:
    """覆盖多目标、最大序号、最长效果证据和派发后中断仍带结果的情形。"""
    facts = {
        "invocation_id": invocation_id,
        "settlement_state": "TIMED_OUT",
        "dispatch_fact": "DISPATCHED",
        "effect_evidence": "PROVIDER_REPORTED_NO_EFFECT",
        "call_error": {"code": "TIMED_OUT", "message": STOP_MESSAGE},
        "policy_action_required": True,
        "target": {"kind": "invocation", "reference": invocation_id},
        "delivery_status": "DELIVERED",
    }
    return inline_budget(Envelope("response", MAX_SEQUENCE, facts), limit)


def provider_meta(
    session: Session,
    obj: ObjectRecord,
    action: str,
    invocation_id: str,
    deadline: float | None,
    result_limit: int | None = None,
) -> dict:
    """预算和实际派发共用同一份受信上下文构造过程。"""
    meta = {
        "op": "invoke",
        "scheme_id": obj.scheme_id,
        "provider_object_id": obj.provider_object_id,
        "action": action,
        "invocation_id": invocation_id,
        "context": ProviderContext(
            session.principal,
            session.session_id,
            session.domain_id,
            session.resolution_scope,
            obj.scheme_id,
            obj.provider_object_id,
            invocation_id,
            deadline,
        ).to_dict(),
    }
    if result_limit is not None:
        meta[RPC_PAYLOAD] = {"version": VERSION, "result": result_limit}
    return meta


def handle_receipt(
    kernel: Kernel, session: Session, handle: Handle, obj: ObjectRecord, receipt: dict
) -> dict:
    """返回本会话获准动作的保守预算，失败时不扩大原有打开回执。"""
    selection = active(kernel, session)
    scheme = kernel.schemes[obj.scheme_id]
    if not selection or not scheme.payload_actions:
        return receipt
    mapped = [
        name
        for name, enabled in (
            ("request", scheme.request_mapping),
            ("result", scheme.result_mapping),
        )
        if enabled and name in selection["mapped_directions"]
    ]
    actions = {}
    result_limit = result_budget(_MAX_INVOCATION, session.frame_limit)
    peer = kernel.processes.get(scheme.domain_id).peer
    for name in sorted(handle.actions & scheme.payload_actions.keys()):
        enabled = set(selection["directions"]) & set(scheme.payload_actions[name])
        if not enabled:
            continue
        limits = {}
        if "result" in enabled:
            limits["result"] = result_limit
        if "request" in enabled:
            meta = provider_meta(session, obj, name, _MAX_INVOCATION, 0.0, limits.get("result"))
            if "result" in mapped and "result" in limits:
                meta[RPC_PAYLOAD]["admission_generation"] = selection["admission_generation"]
            limits["request"] = inline_budget(
                Envelope("request", MAX_SEQUENCE, meta), peer.endpoint.max_bytes
            )
        actions[name] = limits
    if not actions:
        return receipt
    extension = {
        "version": VERSION,
        "admission_generation": selection["admission_generation"],
        "actions": actions,
        "mapped_directions": [d for d in mapped if any(d in limits for limits in actions.values())],
    }
    extended = {**receipt, RPC_PAYLOAD: extension}
    response = extended
    if receipt.get("type") == "handle_installed":
        target = {"kind": "system", "reference": session.hello["system_events"]}
        response = {"target": target, "event": extended}
    if len(encode_envelope(Envelope("response", MAX_SEQUENCE, response))) > session.frame_limit:
        return receipt
    return extended


def dispatch_meta(
    kernel: Kernel, invocation: Invocation, obj: ObjectRecord, scheme: Scheme, domain: Domain
) -> dict:
    """仅向明确参与结果协商的 Provider 下发预算，紧邻帧上限时保留原 E1 空间。"""
    owner = invocation.owner
    meta = provider_meta(
        owner, obj, invocation.action, invocation.invocation_id, invocation.deadline
    )
    selected = active(kernel, owner)
    if (
        selected
        and "result" in selected["directions"]
        and "result" in scheme.payload_actions.get(invocation.action, ())
    ):
        limit = result_budget(invocation.invocation_id, owner.frame_limit)
        meta[RPC_PAYLOAD] = {"version": VERSION, "result": limit}
        if scheme.result_mapping and "result" in selected["mapped_directions"]:
            meta[RPC_PAYLOAD]["admission_generation"] = selected["admission_generation"]
        budget = inline_budget(
            Envelope("request", MAX_SEQUENCE, meta), domain.peer.endpoint.max_bytes
        )
        if len(invocation.payload or b"") > budget:
            del meta[RPC_PAYLOAD]
    return meta
