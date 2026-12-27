# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""会话、方案、句柄和调用路由；用户态业务载荷不在此解码。"""

import asyncio
import itertools
import os
from collections import deque

from ..context import CallerBinding
from ..dependency import DEPENDENCY
from ..endpoint import AsyncEndpoint, Endpoint, EndpointFactory
from ..launch import LaunchCatalog
from ..process_reconciliation import EXIT_ACK
from ..protocol import Envelope, ErrorRecord, ProtocolError, decode_envelope, encode_envelope
from ..rpc_payload import MAX_SEQUENCE, REQUESTS, RESULTS, RPC_PAYLOAD
from ..snapshot_contract import SNAPSHOT_PAGES
from ..wire import MAX_MESSAGE_BYTES, MessageTooLarge, message_wire
from .builtins import bind_actions
from .calls import Calls, encode_wait
from .diagnostics import stats
from .events import Events
from .mappings import Mappings
from .peer import ControlStats
from .processes import Processes
from .references import References
from .rpc_payload import extensions
from .schemes import ProviderSchemes
from .shutdown import Shutdown
from .streams import Streams, complete_setup
from .tables import Invocation, KernelFault, ObjectRecord, Scheme, Session


class Kernel:
    def __init__(
        self,
        *,
        launch_catalog: LaunchCatalog | None = None,
        version: str | None = None,
        endpoint_factory: EndpointFactory = AsyncEndpoint,
    ):
        self.version = version
        self.endpoint_factory = endpoint_factory
        self.rpc_control = ControlStats()
        self._ids = itertools.count(1)
        self.sessions: dict[str, Session] = {}
        self.schemes: dict[str, Scheme] = {}
        self.objects: dict[str, ObjectRecord] = {}
        self.invocations: dict[str, Invocation] = {}
        self.enrollments: dict[str, str] = {}
        self.launch_catalog = launch_catalog if launch_catalog is not None else LaunchCatalog()
        self.processes = Processes(self)
        self.references = References(self)
        self.calls = Calls(self)
        self.changed = asyncio.Event()
        self.events = Events(self)
        self.mappings = Mappings(self)
        self.streams = Streams(self)
        self.shutdown = Shutdown(self)
        self._requests = {}
        self._maintenance: set[asyncio.Task] = set()
        self.root_ns: str | None = None
        self.stop = asyncio.Event()
        self._closing = False
        self._connections: list[tuple[Endpoint, asyncio.Task]] = []
        self.provider_schemes = ProviderSchemes(self)
        self.errors: list[str] = []
        self.fact_revision = 0
        self.policy_requests: dict[str, dict] = {}
        self.policy_decisions = deque(maxlen=64)
        self.unhandled_policy = []
        self.abi_calls = {}
        self.proc_id = self.new_id("scheme")
        self.sys_id = self.new_id("scheme")
        self.time_id = self.new_id("scheme")
        self.builtins = bind_actions(self)
        for scheme_id, name, contract in (
            (self.proc_id, "kernel.proc", "kernel.proc/e1"),
            (self.sys_id, "kernel.sys", "kernel.sys/e1"),
            (self.time_id, "kernel.time", "kernel.time/e0"),
        ):
            self.schemes[scheme_id] = Scheme(
                scheme_id, None, name, contract, frozenset(self.builtins[name])
            )

    def supervision_facts(self, include_confirmed: bool) -> dict:
        """在当前事件循环轮次读取同一修订的域与待裁定事实。"""
        return {
            "domains": self.processes.statuses(include_confirmed=include_confirmed),
            "policy_requests": [
                item for item in self.policy_requests.values() if item["status"] == "pending"
            ],
            "revision": self.fact_revision,
        }

    def new_id(self, kind: str) -> str:
        return f"{kind}:{next(self._ids)}"

    def notify_supervision(self, event):
        self.fact_revision += 1
        for session in self.sessions.values():
            if session.active and session.role == "bootstrap":
                if session.supervision.full():
                    session.supervision_gap = True
                else:
                    session.supervision.put_nowait({**event, "revision": self.fact_revision})
        self.changed.set()

    def maintain(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._maintenance.add(task)

        def finished(task):
            self._maintenance.discard(task)
            if not task.cancelled() and task.exception():
                self.errors.append(repr(task.exception()))

        task.add_done_callback(finished)

    def attach_caller(
        self,
        connection,
        credential: str,
        role: str,
        domain=None,
        *,
        principal=None,
        resolution_scope=None,
        diagnostics=False,
    ) -> None:
        binding = CallerBinding(principal, resolution_scope, diagnostics)
        endpoint = self.endpoint_factory(message_wire(connection))
        self.rpc_control.watch(endpoint)
        task = asyncio.create_task(self._serve_caller(endpoint, credential, role, domain, binding))
        entry = (endpoint, task)
        self._connections.append(entry)

        def finished(task: asyncio.Task) -> None:
            self._connections.remove(entry)
            if not task.cancelled() and task.exception():
                self.errors.append(repr(task.exception()))

        task.add_done_callback(finished)

    async def _serve_caller(self, endpoint, credential, role, domain, binding) -> None:
        session = None
        requests: set[asyncio.Task] = set()
        last_id = 0
        try:
            while True:
                message = decode_envelope(await endpoint.receive())
                if message.kind != "request":
                    raise ProtocolError("Caller 只能发送请求")
                if message.req_id <= last_id:
                    await endpoint.send(
                        encode_envelope(
                            Envelope(
                                "response",
                                message.req_id,
                                error=ErrorRecord("REQUEST_REPLAYED", "旧请求序号不能再次执行"),
                            )
                        )
                    )
                    continue
                last_id = message.req_id
                if message.meta.get("op") == "hello" and session is None:
                    if self.shutdown.active or self._closing:
                        await endpoint.send(
                            encode_envelope(message.failure("SHUTTING_DOWN", "内核已关闭接纳"))
                        )
                        continue
                    if message.meta.get("credential") != credential:
                        await endpoint.send(
                            encode_envelope(message.failure("ACCESS_DENIED", "会话凭证不匹配"))
                        )
                        continue
                    if message.meta.get("requires_ns_root", True) and (
                        self.root_ns is None or binding.resolution_scope is None
                    ):
                        await endpoint.send(
                            encode_envelope(
                                Envelope(
                                    "response",
                                    message.req_id,
                                    error=ErrorRecord("PROVIDER_UNAVAILABLE", "命名根尚未就绪"),
                                )
                            )
                        )
                        continue
                    if any(
                        type(message.meta.get(key, False)) is not bool
                        for key in ("accept_transfers", "accept_channels")
                    ):
                        raise ProtocolError("接收偏好必须为布尔值")
                    try:
                        session = self._new_session(
                            role,
                            domain,
                            binding.principal,
                            message.meta.get("accept_transfers", False),
                            message.meta.get("accept_channels", False),
                            resolution_scope=binding.resolution_scope,
                            diagnostics=binding.diagnostics,
                            mapping_offer=message.meta.get("shared_mapping", ...),
                            payload_offer=message.meta.get(RPC_PAYLOAD, ...),
                            results=message.meta.get(RESULTS),
                            requests_enabled=message.meta.get(REQUESTS),
                            snapshot_pages=message.meta.get(SNAPSHOT_PAGES),
                            exit_ack=message.meta.get(EXIT_ACK),
                            dependency=message.meta.get(DEPENDENCY),
                            frame_limit=endpoint.max_bytes,
                        )
                    except KernelFault as exc:
                        await endpoint.send(
                            encode_envelope(
                                Envelope(
                                    "response",
                                    message.req_id,
                                    error=ErrorRecord(exc.code, str(exc)),
                                )
                            )
                        )
                        continue
                task = asyncio.create_task(self._answer(endpoint, session, message))
                requests.add(task)
                self._requests[task] = message.meta.get("op")
                task.add_done_callback(lambda task: self._requests.pop(task, None))
                task.add_done_callback(requests.discard)
        except EOFError, OSError, ConnectionError, ProtocolError:
            pass
        finally:
            if role == "bootstrap":
                self.stop.set()
            if session is not None:
                session.deactivate()
                self.streams.session_closed(session)
            for task in requests:
                task.cancel()
            await asyncio.gather(*requests, return_exceptions=True)
            if session is not None:
                for handle in list(session.handles):
                    await self._close(session, handle)
                for invocation in list(self.invocations.values()):
                    if invocation.owner is session:
                        self.calls.unobserve(invocation)
                self.sessions.pop(session.session_id, None)
                self.mappings.invalidate()
                self.processes.collect()
            await endpoint.aclose()

    def _new_session(
        self,
        role,
        domain,
        principal,
        accept_transfers,
        accept_channels=False,
        *,
        resolution_scope=None,
        diagnostics=False,
        mapping_offer=...,
        payload_offer=...,
        results=False,
        requests_enabled=False,
        snapshot_pages=False,
        exit_ack=False,
        dependency=False,
        frame_limit=MAX_MESSAGE_BYTES,
    ) -> Session:
        CallerBinding(principal, resolution_scope, diagnostics)
        has_root = self.root_ns is not None and resolution_scope is not None
        needed = 2 + has_root + (role == "bootstrap")
        if not self.references.has_capacity(needed):
            raise KernelFault("QUOTA_EXCEEDED", "无法为会话保留初始引用")
        session = Session(
            self.new_id("session"),
            role,
            domain,
            principal=principal,
            resolution_scope=resolution_scope,
            accept_transfers=accept_transfers,
            accept_channels=accept_channels,
            frame_limit=frame_limit,
        )
        try:
            session.hello = {
                "session_id": session.session_id,
                "version": self.version,
                "kernel_pid": os.getpid(),
                "principal": session.principal,
                "domain_id": session.domain_id,
                **({DEPENDENCY: True} if domain and dependency is True else {}),
                **extensions(
                    self.mappings, session, mapping_offer, payload_offer, results, requests_enabled
                ),
                "system_events": self.new_id("system_events"),
                "resolution_scope": resolution_scope,
                "ns_root_handle": self._install(
                    session, self.root_ns, resolution_scope, set(), root=True
                )
                if has_root
                else None,
                "sys_handle": self._root_handle(
                    session,
                    self.sys_id,
                    self.schemes[self.sys_id].actions if diagnostics else {"info"},
                ),
                "time_handle": self._root_handle(
                    session, self.time_id, self.schemes[self.time_id].actions
                ),
            }
            if role == "bootstrap":
                actions = self.schemes[self.proc_id].actions
                if exit_ack is True:
                    session.hello[EXIT_ACK] = True
                else:
                    actions = actions - {"ack_exit"}
                session.hello["proc_handle"] = self._root_handle(session, self.proc_id, actions)
                session.hello["supervision_events"] = self.new_id("supervision_events")
                if snapshot_pages is True:
                    session.hello[SNAPSHOT_PAGES] = True
        except KernelFault:
            for handle in session.handles.values():
                self.objects.pop(handle.object_id, None)
                self.references.nodes.pop(handle.handle_id, None)
            raise
        self.sessions[session.session_id] = session
        return session

    def _install(
        self,
        session,
        scheme_id,
        provider_object_id,
        actions,
        *,
        root=False,
        parent=None,
        grant=None,
    ) -> str:
        self.references.capacity(session)
        obj = ObjectRecord(self.new_id("object"), scheme_id, provider_object_id, root=root)
        handle = self.references.install(
            session, obj, actions, parent=parent, grant=grant, root=root
        )
        self.objects[obj.object_id] = obj
        return handle.handle_id

    def _root_handle(self, session, scheme_id, actions) -> str:
        return self._install(session, scheme_id, "root", actions, root=True)

    def source_live(self, session, source):
        if not session.active or source.handle_id not in session.handles:
            raise KernelFault("INVALID_HANDLE", "建立期间源引用或会话已关闭")
        self._target(session, source.handle_id)

    def derived(self, session, obj, parent, actions):
        node = self.references.install(
            session,
            obj,
            actions,
            parent=parent,
            grant={
                "basis": parent.basis,
                "expiry": parent.expiry,
                "kind": "none",
                "allowlist": frozenset(),
                "depth": 0,
            },
        )
        self.objects[obj.object_id] = obj
        return node

    def drop_reference(self, node):
        if node.live_ref:
            node.live_ref = False
            obj = self.objects[node.object_id]
            obj.refs -= 1
            self.maintain(self._release(obj))

    async def close_provider(self, domain, scheme, reference):
        if domain.state in ("ready", "draining") and not domain.reaped:
            try:
                await self._rpc(
                    domain, {"op": "close", "scheme_id": scheme, "provider_object_id": reference}
                )
            except KernelFault:
                pass

    def _target(self, session, reference):
        handle = session.handles.get(reference)
        if handle is None:
            raise KernelFault("INVALID_HANDLE", "句柄不属于当前会话")
        if handle.kind != "resource":
            raise KernelFault("INVALID_ARGUMENT", "该操作需要普通资源句柄")
        self.references.check(handle)
        obj = self.objects[handle.object_id]
        scheme = self.schemes[obj.scheme_id]
        if scheme.domain_id is not None:
            domain = self.processes.get(scheme.domain_id)
            if domain.state in ("failed", "stopped") or domain.reaped:
                raise KernelFault("STALE_REFERENCE", "目标实例已经终结")
            if domain.state != "ready":
                raise KernelFault("PROVIDER_UNAVAILABLE", "目标未就绪")
        return handle, obj, scheme

    async def _answer(self, endpoint, session, request):
        try:
            if session is None or not session.active:
                raise KernelFault("SESSION_REQUIRED", "须先建立会话")
            meta, payload = await self._dispatch(session, request)
            reply = Envelope("response", request.req_id, meta, payload)
        except KernelFault as exc:
            reply = request.failure(exc.code, str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            reply = request.failure("INVALID_ARGUMENT", str(exc))
        except Exception as exc:
            self.errors.append(repr(exc))
            reply = request.failure("INTERNAL_ERROR", repr(exc))
        operation = request.meta.get("op")
        if isinstance(operation, str):
            counts = self.abi_calls.setdefault(operation, {"accepted": 0, "rejected": 0})
            counts["rejected" if reply.error else "accepted"] += 1
        try:

            def prepare():
                try:
                    outgoing = self.calls.delivery(session, request, reply)
                    outgoing = self.events.delivery(session, outgoing)
                    outgoing = self.streams.delivery(session, outgoing)
                    outgoing = self.mappings.delivery(session, request, outgoing)
                except KernelFault as exc:
                    outgoing = request.failure(exc.code, str(exc))
                if operation == "wait" and "delivery_status" in outgoing.meta:
                    return encode_wait(outgoing, endpoint.max_bytes)
                return encode_envelope(outgoing)

            await endpoint.send(b"", prepare=prepare)
        except MessageTooLarge:
            await endpoint.aclose()
        except ConnectionError, OSError:
            if operation in ("map", "shared_mapping") and session is not None:
                self.mappings.close((session.session_id, request.req_id))
        finally:
            if operation == "shutdown" and not reply.error:
                self.shutdown.commit_response()

    async def _dispatch(self, session, request):
        meta, op = request.meta, request.meta.get("op")
        if request.req_id > MAX_SEQUENCE and (
            RPC_PAYLOAD in session.hello or SNAPSHOT_PAGES in session.hello
        ):
            raise KernelFault("INVALID_ARGUMENT", "已协商的正文预算仅支持 uint64 请求编号")
        if op == "hello":
            return session.hello, None
        if op == "shutdown":
            return await self.shutdown.request(session, meta), None
        if op in ("map", "shared_mapping"):
            return await self.mappings.dispatch(session, request), None
        if self._closing:
            raise KernelFault("PROVIDER_UNAVAILABLE", "实验正在结束")
        if self.shutdown.active and op not in ("wait", "close", "cancel", "read", "write"):
            raise KernelFault("SHUTTING_DOWN", "内核已关闭新工作接纳")
        if op == "register":
            if session.role != "bootstrap":
                raise KernelFault("ACCESS_DENIED", "会话无注册资格")
            async with self.provider_schemes.lock:
                return await self.provider_schemes.register(session, meta), None
        if op == "open":
            return await complete_setup(self.provider_schemes.open(session, meta)), None
        if op == "subscribe":
            return await complete_setup(self.events.subscribe(session, meta)), None
        if op == "channel":
            return await complete_setup(self.streams.create(session, meta, request.req_id)), None
        if op in ("read", "write"):
            return await self.streams.io(session, request)
        if op == "dup":
            return self.references.dup(session, meta), None
        if op == "revoke":
            return await self.references.revoke(session, meta["selector"]), None
        if op == "cancel":
            invocation = self.calls.owned(session, meta["invocation"])
            accepted = self.calls.interrupt(invocation, "CANCELLED")
            return {"accepted": accepted, "terminal": invocation.terminal.is_set()}, None
        if op == "invoke":
            return self.calls.invoke(session, request), None
        if op == "wait":
            if "invocation" in meta:
                return await self.calls.wait(session, meta)
            if "sync_parent" in meta:
                raise KernelFault("INVALID_ARGUMENT", "只有单项调用等待可声明同步来源")
            return await self.events.wait(session, meta)
        if op == "close":
            return await self._close(session, meta["reference"]), None
        raise KernelFault("NOT_SUPPORTED", "尚未实现的实验入口")

    async def _rpc(self, domain, meta, payload=None, *, prepare=None, reply_timeout=2):
        try:
            reply = await domain.peer.exchange(
                meta, payload, prepare=prepare, timeout=reply_timeout
            )
        except MessageTooLarge as exc:
            raise KernelFault("MESSAGE_TOO_LARGE", str(exc)) from exc
        except TimeoutError as exc:
            raise KernelFault("RPC_TIMEOUT", "回复等待到期，不能据此判定端点失效") from exc
        except (ConnectionError, OSError) as exc:
            if not domain.expected_stop and domain.state not in ("stopped", "failed"):
                domain.state = "failed"
                self.notify_supervision({"type": "endpoint_failed", "domain_id": domain.domain_id})
            raise KernelFault("PROVIDER_UNAVAILABLE", "提供者端点失效") from exc
        return reply

    @staticmethod
    def _require_ok(reply):
        if reply.error is not None:
            raise KernelFault(reply.error.code, reply.error.message)
        return reply.meta

    async def _release(self, obj):
        if obj.refs or obj.pins or self.objects.pop(obj.object_id, None) is None:
            return
        scheme = self.schemes[obj.scheme_id]
        if not obj.root and scheme.domain_id is not None:
            domain = self.processes.get(scheme.domain_id)
            await self.close_provider(domain, scheme.scheme_id, obj.provider_object_id)
        self.processes.schedule_collection()

    async def _close(self, session, reference):
        handle = session.handles.pop(reference, None)
        if handle is not None:
            self.mappings.invalidate()
            self.events.close(handle)
            self.streams.close(handle)
            if handle.live_ref:
                handle.live_ref = False
                obj = self.objects[handle.object_id]
                obj.refs -= 1
                await self._release(obj)
            self.processes.schedule_collection()
            self.changed.set()
            return {"closed": True}
        invocation = self.invocations.get(reference)
        if invocation is not None and invocation.owner is session and invocation.observed:
            self.calls.unobserve(invocation)
            return {"closed": True}
        raise KernelFault("INVALID_HANDLE", "引用不属于当前会话或已经关闭")

    def stats(self) -> dict:
        """读取当前资源及本次开机的累计进程计数。"""
        return stats(self)

    async def aclose(self):
        if self.shutdown.task is not None:
            await asyncio.shield(self.shutdown.task)
        self._closing = True
        self.events.aclose()
        self.mappings.aclose()
        self.streams.aclose()
        await self.processes.aclose()
        connections = tuple(self._connections)
        for endpoint, _ in connections:
            await endpoint.aclose()
        await asyncio.gather(*(task for _, task in connections))
        if self.shutdown.response_task:
            await self.shutdown.response_task
        await asyncio.gather(*(x.task for x in list(self.invocations.values())))
        while self._maintenance:
            await asyncio.gather(*list(self._maintenance))
        self.mappings.settlement.aclose()
        self.unhandled_policy.extend(self.policy_requests.values())
        self.policy_requests.clear()

    def report(self):
        return {
            "stats": self.stats(),
            "domains": [
                d.snapshot()
                for d in itertools.chain(
                    self.processes.domains.values(), self.processes.history.values()
                )
            ],
            "errors": list(self.errors),
            "policy_decisions": list(self.policy_decisions),
            "unhandled_policy": self.unhandled_policy,
            "shutdown": self.shutdown.report,
            "abi_calls": self.abi_calls,
        }
