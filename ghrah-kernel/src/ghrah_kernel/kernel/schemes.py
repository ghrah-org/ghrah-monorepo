# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""方案注册与资源路径解析。"""

import asyncio

from ..context import ProviderContext
from ..mapping_contract import MAPPING_VERSION, SHARED_MAPPING, local_backend, validate_producer
from ..rpc_payload import REQUESTS, RESULTS, RPC_PAYLOAD, provider_actions
from .rpc_payload import handle_receipt
from .tables import Domain, KernelFault, Scheme


class ProviderSchemes:
    """核对提供者注册包，并沿命名空间解析资源。"""

    def __init__(self, kernel):
        self.kernel = kernel
        self.lock = asyncio.Lock()

    async def register(self, session, meta):
        domain = self.kernel.processes.get(meta["domain"])
        specs, key = meta["schemes"], meta["registration_key"]
        if not isinstance(key, str) or not key or not isinstance(specs, list) or not specs:
            raise KernelFault("INVALID_ARGUMENT", "必须提供方案包和注册键")
        if not isinstance(domain, Domain) or domain.domain_id in self.kernel.processes.retiring:
            raise KernelFault("DOMAIN_RETIRED", "域已终结")
        if domain.registration is not None:
            owner, old_key, old_specs, result = domain.registration
            if session.session_id == owner and key == old_key and specs == old_specs:
                # 退出确认前仅重放原会话持有的编号，不重新发布或复活已关闭的根。
                return {**result, **domain.snapshot()}
        if domain.reaped or domain.state in ("failed", "stopped"):
            raise KernelFault("DOMAIN_RETIRED", "域已终结")
        if domain.registration is not None:
            raise KernelFault("REGISTRATION_CONFLICT", "该实例已提交不可变方案包")
        described = self.kernel._require_ok(
            await self.kernel._rpc(
                domain,
                {
                    "op": "describe",
                    "enrollment": self.kernel.enrollments[domain.domain_id],
                },
            )
        )
        if self.kernel.shutdown.active or self.kernel._closing:
            raise KernelFault("SHUTTING_DOWN", "方案包提交前已关闭接纳")
        if len({spec["name"] for spec in specs}) != len(specs):
            raise KernelFault("CONTRACT_MISMATCH", "同域方案名重复")
        if sorted(specs, key=lambda x: x["name"]) != sorted(
            described["schemes"], key=lambda x: x["name"]
        ):
            raise KernelFault("CONTRACT_MISMATCH", "方案包与提供者声明不一致")
        actions = self._mapping_actions(described, specs)
        try:
            payloads = (
                provider_actions(described[RPC_PAYLOAD], specs) if RPC_PAYLOAD in described else {}
            )
        except ValueError as exc:
            raise KernelFault("CONTRACT_MISMATCH", str(exc)) from exc
        records = [
            Scheme(
                self.kernel.new_id("scheme"),
                domain.domain_id,
                spec["name"],
                spec["contract"],
                frozenset(spec["actions"]),
                frozenset(actions.get(spec["name"], ())),
                payloads.get(spec["name"], {}),
                described.get(RESULTS) is True,
                described.get(REQUESTS) is True,
            )
            for spec in specs
        ]
        root_count = len(records)
        if len(session.handles) + root_count > self.kernel.references.max_handles or (
            not self.kernel.references.has_capacity(root_count)
        ):
            raise KernelFault("QUOTA_EXCEEDED", "整包发布缺少根引用额度")
        if domain.domain_id in self.kernel.references.domains:
            raise KernelFault("REVOKED", "实例已撤权，不能发布根引用")
        mapping = {record.name: record.scheme_id for record in records}
        self.kernel._require_ok(
            await self.kernel._rpc(domain, {"op": "bind_schemes", "schemes": mapping})
        )
        if not session.active:
            raise KernelFault("SESSION_REQUIRED", "登记会话已关闭")
        if domain.reaped or domain.state != "starting":
            raise KernelFault("DOMAIN_RETIRED", "核定期间域已终结")
        for record in records:
            self.kernel.schemes[record.scheme_id] = record
        domain.schemes, domain.state = mapping, "ready"
        roots = {
            record.name: self.kernel._root_handle(session, record.scheme_id, record.actions)
            for record in records
        }
        if domain.kind == "namespace":
            self.kernel.root_ns = mapping["ns"]
        result = {
            **domain.snapshot(),
            "scheme_handles": roots,
            "scheme_refs": {
                record.name: {
                    "scheme_id": record.scheme_id,
                    "domain_id": domain.domain_id,
                }
                for record in records
            },
        }
        domain.registration = (session.session_id, key, specs, result)
        return result

    @staticmethod
    def _mapping_actions(described, specs):
        if SHARED_MAPPING not in described:
            return {}
        try:
            offer = validate_producer(described[SHARED_MAPPING], specs)
        except ValueError as exc:
            raise KernelFault("CONTRACT_MISMATCH", str(exc)) from exc
        if MAPPING_VERSION in offer["versions"] and local_backend() in offer["backends"]:
            return offer["actions"]
        return {}

    async def open(self, session, meta):
        parent, base, scheme = self.kernel._target(session, meta["base"])
        with self.kernel.references.hold_open_source(parent):
            return await self._open(session, parent, base, scheme, meta)

    async def _open(self, session, parent, base, scheme, meta):
        if not parent.can_open:
            raise KernelFault("ACCESS_DENIED", "此引用没有打开子资源的权限")
        path = meta["path"]
        if not isinstance(path, str):
            raise KernelFault("INVALID_ARGUMENT", "路径必须为字符串")
        provider_object = base.provider_object_id
        for _ in range(8):
            if scheme.domain_id is None:
                raise KernelFault("NOT_SUPPORTED", "内置根不支持子路径")
            domain = self.kernel.processes.get(scheme.domain_id)
            if domain.state != "ready" or domain.reaped:
                raise KernelFault("STALE_REFERENCE", "解析目标实例已终结")

            def prepare(request):
                self.kernel.references.check(parent)
                if not session.active or domain.state != "ready" or domain.reaped:
                    raise KernelFault("STALE_REFERENCE", "打开提交前会话或目标失效")
                if domain.domain_id in self.kernel.references.domains:
                    raise KernelFault("REVOKED", "目标实例已撤权")
                return request

            reply = self.kernel._require_ok(
                await self.kernel._rpc(
                    domain,
                    {
                        "op": "open",
                        "scheme_id": scheme.scheme_id,
                        "provider_object_id": provider_object,
                        "path": path,
                        "principal": session.principal,
                        "context": ProviderContext(
                            session.principal,
                            session.session_id,
                            session.domain_id,
                            session.resolution_scope,
                            scheme.scheme_id,
                            provider_object,
                        ).to_dict(),
                    },
                    prepare=prepare,
                )
            )
            if reply["result"] == "redirect":
                target = self.kernel.schemes.get(reply["scheme_id"])
                if target is None or target.domain_id is None:
                    raise KernelFault("NOT_FOUND", "命名服务返回未注册方案")
                target_domain = self.kernel.processes.get(target.domain_id)
                if reply["domain_id"] != target_domain.domain_id:
                    raise KernelFault("STALE_REFERENCE", "绑定的实例不匹配")
                scheme, provider_object, path = target, "root", reply["path"]
                continue
            if reply["result"] != "opened":
                raise KernelFault("PROTOCOL_ERROR", "无效打开答复")
            try:
                grant = self.kernel.references.grant(session, scheme, reply)
                actions = (
                    self.kernel.references.strings(reply["actions"])
                    & grant["actions"]
                    & scheme.actions
                )
                requested = meta.get("actions")
                if requested is not None:
                    requested = self.kernel.references.strings(requested)
                    if not requested <= actions:
                        raise KernelFault("ACCESS_DENIED", "请求动作超出许可")
                    actions = requested
                if not session.active or domain.state != "ready" or domain.reaped:
                    raise KernelFault("STALE_REFERENCE", "安装前目标或会话失效")
                handle = self.kernel._install(
                    session,
                    scheme.scheme_id,
                    reply["provider_object_id"],
                    actions,
                    parent=parent,
                    grant=grant,
                )
            except KernelFault, KeyError, TypeError, ValueError:
                if domain.state == "ready" and not domain.reaped:
                    await self.kernel._rpc(
                        domain,
                        {
                            "op": "close",
                            "scheme_id": scheme.scheme_id,
                            "provider_object_id": reply["provider_object_id"],
                        },
                    )
                raise
            receipt = {
                "handle_id": handle,
                "scheme_id": scheme.scheme_id,
                "domain_id": domain.domain_id,
                "contract": scheme.contract,
                "basis": list(grant["basis"]),
                "expiry": session.handles[handle].expiry,
            }
            node = session.handles[handle]
            return handle_receipt(
                self.kernel, session, node, self.kernel.objects[node.object_id], receipt
            )
        raise KernelFault("PROTOCOL_ERROR", "命名转交次数超限")
