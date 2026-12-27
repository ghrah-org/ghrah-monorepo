# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管 Provider 的最小消息端口；参数、可信上下文和效果证据分别传递。"""

import asyncio
import inspect
import logging
import secrets
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from .channel_endpoint import DataEndpoint
from .client import RemoteError
from .context import ProviderContext
from .dependency import handling
from .direct_download import CHANNEL_DELIVERY_TIMEOUT_SECONDS, TRANSPORT
from .endpoint import Endpoint
from .kernel_client import KernelClient
from .mapping import map_descriptor, mapping_resource_error, receive_descriptor
from .mapping_contract import (
    MAPPING_VERSION,
    SHARED_MAPPING,
    MappingWindow,
    offer,
    validate_producer,
)
from .payloads import decode_payload, encode_payload
from .protocol import Envelope, ErrorRecord, ProtocolError, decode_envelope, encode_envelope
from .rpc_payload import (
    REFERENCE,
    REQUESTS,
    RESULTS,
    RPC_PAYLOAD,
    VERSION,
    declaration,
    encode_inline,
    provider_actions,
    reference_error,
)
from .rpc_requests import receive_request, request_capacity
from .rpc_results import FrozenResults, write_result_error
from .wire import MessageTooLarge

type Effect = Literal["NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"]
type OpenHandler = Callable[[ProviderContext, str], dict | Awaitable[dict]]
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DownloadSource:
    """Provider 同意交付的字节流及可随控制回执返回的少量元数据。"""

    metadata: dict
    send: Callable[[DataEndpoint], Awaitable[None]]


type DownloadHandler = Callable[
    [ProviderContext, str, dict], DownloadSource | Awaitable[DownloadSource]
]


@dataclass(frozen=True, slots=True)
class ProviderResult:
    """handler 显式报告结果与效果；不按动作名或成功状态猜测。"""

    value: Any
    reported_effect: Effect

    def __post_init__(self) -> None:
        if self.reported_effect not in ("NO_EFFECT", "EFFECT_OCCURRED", "UNKNOWN"):
            raise ValueError("未知的 Provider 效果证据")


class ProviderFault(Exception):  # noqa: N818
    """Provider 显式错误；异常或取消缺少效果证据时保留 UNKNOWN。"""

    def __init__(self, code: str, message: str, *, effect: Effect = "UNKNOWN") -> None:
        super().__init__(message)
        self.code = code
        self.effect = ProviderResult(None, effect).reported_effect


def check_write_result(value: Any) -> None:
    """在 invoke 提交前检查成功回执的硬上限。仅用于可回滚写入，不预留动态额度。"""
    if code := write_result_error(len(encode_payload(value))):
        raise ProviderFault(code, "写入回执超过当前传输上限", effect="NO_EFFECT")


type InvokeHandler = Callable[
    [ProviderContext, str, Any], ProviderResult | Awaitable[ProviderResult]
]
type MapHandler = Callable[
    [ProviderContext, str, Any, int, memoryview], MappingWindow | Awaitable[MappingWindow]
]


class Provider:
    """实现注册、打开、调用、取消与关闭；领域 handler 只消费自己的参数。"""

    def __init__(
        self,
        endpoint: Endpoint,
        enrollment: str,
        schemes: list[dict],
        *,
        open_handler: OpenHandler,
        invoke_handler: InvokeHandler,
        close_handler: Callable[[str, str], Any] | None = None,
        map_handler: MapHandler | None = None,
        mapping_actions: dict[str, list[str]] | None = None,
        rpc_payload_actions: dict[str, dict[str, list[str]]] | None = None,
        download_handler: DownloadHandler | None = None,
        channel_caller: KernelClient | None = None,
    ) -> None:
        if not schemes or len({x["name"] for x in schemes}) != len(schemes):
            raise ValueError("Provider 必须声明不重名的方案")
        self.endpoint = endpoint
        self.enrollment = enrollment
        self.schemes = schemes
        self.open_handler = open_handler
        self.invoke_handler = invoke_handler
        self.close_handler = close_handler
        self.map_handler = map_handler
        self.mapping_offer = None
        self.results = FrozenResults()
        self.request_bytes = request_capacity()
        self.payload_offer = None
        if rpc_payload_actions is not None:
            self.payload_offer = declaration("provider", actions=rpc_payload_actions)
            provider_actions(self.payload_offer, schemes)
        if mapping_actions is not None:
            if map_handler is None:
                raise ValueError("声明共享映射生产动作需要映射处理器")
            self.mapping_offer = validate_producer(
                {
                    **offer("producer"),
                    "actions": {name: list(items) for name, items in mapping_actions.items()},
                },
                schemes,
            )
        if (download_handler is None) != (channel_caller is None):
            raise ValueError("下载处理程序需要可接收通道的 Caller 会话")
        self.download_handler = download_handler
        self.channel_caller = channel_caller
        self._downloads: dict[str, tuple[DownloadSource, asyncio.TimerHandle]] = {}
        self._sending_downloads: dict[str, asyncio.Task] = {}
        self._download_prefix = f"download:{secrets.token_hex(16)}:"
        self._next_download = 0
        self.bound: dict[str, dict] = {}
        self._mapping: dict[str, str] | None = None
        self.pending: dict[str, asyncio.Task] = {}

    async def serve(self) -> None:
        """消费 Kernel 专用端点，连接关闭时收束本 Provider 的请求。"""
        tasks: set[asyncio.Task] = set()
        downloads = asyncio.create_task(self._serve_downloads()) if self.channel_caller else None
        try:
            while True:
                request = decode_envelope(await self.endpoint.receive())
                if request.kind != "request":
                    raise ProtocolError("Provider 只接收 Kernel 请求")
                if len(tasks) >= 64 and request.meta.get("op") not in ("cancel", "release_result"):
                    await self.endpoint.send(
                        encode_envelope(
                            Envelope(
                                "response", request.req_id, error=ErrorRecord("BUSY", "请求已满")
                            )
                        )
                    )
                    continue
                task = asyncio.create_task(self._answer(request))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except EOFError, OSError, ConnectionError:
            pass
        finally:
            if downloads is not None:
                downloads.cancel()
                await asyncio.gather(downloads, return_exceptions=True)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.results.clear()
            for reference in tuple(self._downloads):
                self._take_download(reference)
            await self.endpoint.aclose()

    async def _serve_downloads(self) -> None:
        caller = self.channel_caller
        async with asyncio.TaskGroup() as deliveries:
            while True:
                try:
                    event = await caller.wait_event(timeout_ms=3000)
                except RemoteError as exc:
                    if exc.code == "WAIT_TIMEOUT":
                        continue
                    return
                except OSError, TimeoutError:
                    return
                if event.get("type") != "channel_installed" or event.get("transport") != TRANSPORT:
                    continue
                reference = event["provider_object_id"]
                source = self._take_download(reference)
                sender = deliveries.create_task(self._send_download(caller, event, source))
                self._sending_downloads[reference] = sender
                sender.add_done_callback(
                    lambda _, reference=reference: self._sending_downloads.pop(reference, None)
                )

    async def _send_download(self, caller, event, source) -> None:
        try:
            if source is None:
                with suppress(RemoteError):
                    await caller.close(event["handle_id"])
                return
            async with await caller.receive_channel(event) as endpoint:
                await source.send(endpoint)
        except ProviderFault, RemoteError, OSError, TimeoutError:
            # 撤回、接收端断线或会话退出时，端点上下文统一完成清理。
            return
        except Exception:
            LOGGER.exception("Provider 数据通道发送失败")

    async def _prepare_download(self, context, spec, meta):
        action, parameters = meta["action"], meta["parameters"]
        if action not in spec["actions"] or not isinstance(parameters, dict):
            raise ProviderFault("INVALID_ARGUMENT", "通道动作或参数不符合方案")
        source = self.download_handler(context, action, parameters)
        if inspect.isawaitable(source):
            source = await source
        if not isinstance(source, DownloadSource):
            raise TypeError("下载处理程序必须返回 DownloadSource")
        self._next_download += 1
        reference = f"{self._download_prefix}{self._next_download}"
        expiry = asyncio.get_running_loop().call_later(
            CHANNEL_DELIVERY_TIMEOUT_SECONDS, self._take_download, reference
        )
        self._downloads[reference] = (source, expiry)
        return {
            "provider_object_id": reference,
            "peer_target_session_id": self.channel_caller.session["session_id"],
            "transport": TRANSPORT,
            "data_metadata": source.metadata,
        }, None

    def _take_download(self, reference: str) -> DownloadSource | None:
        prepared = self._downloads.pop(reference, None)
        if prepared is None:
            return None
        source, expiry = prepared
        expiry.cancel()
        return source

    async def _answer(self, request: Envelope) -> None:
        invocation = (
            request.meta.get("invocation_id")
            if request.meta.get("op") in ("invoke", "map")
            else None
        )
        if invocation is not None:
            self.pending[invocation] = asyncio.current_task()
        try:
            try:
                meta, payload = await self._dispatch(request)
                reply = Envelope("response", request.req_id, meta, payload)
            except asyncio.CancelledError:
                reply = Envelope(
                    "response",
                    request.req_id,
                    {"reported_effect": "UNKNOWN"},
                    error=ErrorRecord("CANCELLED", "调用已取消，效果未经核定"),
                )
            except ProviderFault as exc:
                reply = Envelope(
                    "response",
                    request.req_id,
                    {"reported_effect": exc.effect},
                    error=ErrorRecord(exc.code, str(exc)),
                )
            except (ValueError, TypeError, KeyError) as exc:
                reply = Envelope(
                    "response",
                    request.req_id,
                    {"reported_effect": "UNKNOWN"},
                    error=ErrorRecord("INVALID_ARGUMENT", str(exc)),
                )
            except Exception as exc:
                reply = Envelope(
                    "response",
                    request.req_id,
                    {"reported_effect": "UNKNOWN"},
                    error=ErrorRecord("PROVIDER_ERROR", str(exc)),
                )
            try:
                try:
                    limit = None
                    if request.meta.get("op") == "invoke" and reply.error is None:
                        limit = request.meta.get(RPC_PAYLOAD, {}).get("result")
                        reply = self.results.prepare(request, reply, self.endpoint.max_bytes)
                    data = encode_inline(reply, self.endpoint.max_bytes, limit)
                except MessageTooLarge:
                    if REFERENCE in reply.meta:
                        self.results.drop(invocation)
                    reply = Envelope(
                        "response",
                        request.req_id,
                        {"reported_effect": reply.meta.get("reported_effect", "UNKNOWN")},
                        error=ErrorRecord("MESSAGE_TOO_LARGE", "Provider 结果超过端点消息上限"),
                    )
                    data = encode_envelope(reply)
                await self.endpoint.send(data)
            except MessageTooLarge:
                # 即使端点被配置为更小的上限，也不留下未观察的后台任务异常。
                await self.endpoint.aclose()
            except ConnectionError, OSError:
                pass
        finally:
            if invocation is not None:
                self.pending.pop(invocation, None)

    async def _dispatch(self, request: Envelope) -> tuple[dict, bytes | None]:
        meta, op = request.meta, request.meta.get("op")
        if op == "describe":
            if meta.get("enrollment") != self.enrollment:
                raise ProviderFault("ACCESS_DENIED", "启动注册凭证不匹配")
            result = {"schemes": self.schemes}
            if self.payload_offer is not None:
                result[RPC_PAYLOAD] = self.payload_offer
                if any(
                    "result" in dirs
                    for actions in self.payload_offer["actions"].values()
                    for dirs in actions.values()
                ):
                    result[RESULTS] = True
                if any(
                    "request" in dirs
                    for actions in self.payload_offer["actions"].values()
                    for dirs in actions.values()
                ):
                    result[REQUESTS] = True
            if self.mapping_offer is not None:
                result[SHARED_MAPPING] = self.mapping_offer
            return result, None
        if op == "bind_schemes":
            mapping = meta["schemes"]
            if set(mapping) != {x["name"] for x in self.schemes} or (
                self._mapping is not None and self._mapping != mapping
            ):
                raise ProviderFault("CONTRACT_MISMATCH", "方案绑定不完整或试图换代")
            if not all(isinstance(x, str) and x for x in mapping.values()) or len(
                set(mapping.values())
            ) != len(mapping):
                raise ValueError("方案实例引用无效")
            self._mapping = dict(mapping)
            self.bound = {mapping[x["name"]]: x for x in self.schemes}
            return {"bound": True}, None
        if op == "release_result":
            self.results.drop(meta["invocation_id"])
            return {"released": True}, None
        spec = self.bound.get(meta.get("scheme_id"))
        if spec is None:
            raise ProviderFault("NOT_FOUND", "未绑定的方案实例")
        if op == "cancel":
            task = self.pending.get(meta["invocation_id"])
            if task is not None:
                task.cancel()
            return {"cancel_requested": task is not None}, None
        if op == "close":
            if meta["provider_object_id"].startswith(self._download_prefix):
                reference = meta["provider_object_id"]
                self._take_download(reference)
                if sender := self._sending_downloads.get(reference):
                    # 发送者可能正在读上游；结束本端时也应解除这个等待。
                    sender.cancel()
                return {"closed": True}, None
            if self.close_handler is not None:
                result = self.close_handler(meta["scheme_id"], meta["provider_object_id"])
                if inspect.isawaitable(result):
                    await result
            return {"closed": True}, None
        if op not in ("open", "invoke", "map", "channel"):
            raise ProviderFault("NOT_SUPPORTED", "此 Provider 未实现该端口")
        if op == "channel" and (
            self.download_handler is None or meta.get("transport") != TRANSPORT
        ):
            raise ProviderFault("NOT_SUPPORTED", "此 Provider 未实现独立下载")
        context = ProviderContext(**meta["context"])
        if (
            context.scheme_id != meta["scheme_id"]
            or context.provider_object_id != meta["provider_object_id"]
        ):
            raise ValueError("可信上下文与目标不一致")
        if op == "open":
            result = self.open_handler(context, meta["path"])
            if inspect.isawaitable(result):
                result = await result
            return result, None
        if op == "channel":
            return await self._prepare_download(context, spec, meta)
        if not context.invocation_id or context.invocation_id != meta["invocation_id"]:
            raise ValueError("可信调用编号不一致")
        action = meta["action"]
        if action not in spec["actions"]:
            raise ProviderFault("UNKNOWN_ACTION", "方案未声明该动作", effect="NO_EFFECT")
        if op == "map":
            frozen = "result_invocation" in meta
            if frozen:
                actions = (self.payload_offer or {}).get("actions", {}).get(spec["name"], {})
                if meta.get("protocol_version") != MAPPING_VERSION or "result" not in actions.get(
                    action, ()
                ):
                    raise ProviderFault("NOT_SUPPORTED", "此动作未协商结果映射")
            elif self.map_handler is None:
                raise ProviderFault("NOT_SUPPORTED", "此 Provider 未实现共享映射")
            elif "protocol_version" in meta:
                version = meta["protocol_version"]
                if (
                    type(version) is not int
                    or version != MAPPING_VERSION
                    or self.mapping_offer is None
                ):
                    raise ProviderFault("NOT_SUPPORTED", "此 Provider 未声明共享映射扩展")
                if action not in self.mapping_offer["actions"].get(spec["name"], ()):
                    raise ProviderFault("ACCESS_DENIED", "此 Scheme 动作未声明可映射")
            arguments = None if frozen else decode_payload(request.opaque_payload)
            try:
                fd = await receive_descriptor(meta["data_offer"])
            except RemoteError as exc:
                raise ProviderFault(exc.code, str(exc)) from exc
            try:
                region = map_descriptor(fd, meta["capacity"], write=True)
            except OSError as exc:
                code = (
                    "MAPPING_RESOURCE_EXHAUSTED"
                    if mapping_resource_error(exc)
                    else "MAPPING_UNAVAILABLE"
                )
                raise ProviderFault(code, "Provider 无法建立宿主写入视图") from exc
            with region, memoryview(region) as view:
                if frozen:
                    try:
                        window = self.results.read(meta, view)
                    except RemoteError as exc:
                        raise ProviderFault(exc.code, str(exc)) from exc
                else:
                    window = self.map_handler(context, action, arguments, meta["offset"], view)
                if inspect.isawaitable(window):
                    window = await window
            if not isinstance(window, MappingWindow):
                raise TypeError("映射 handler 必须返回 MappingWindow")
            return {"length": window.length, "eof": window.eof, "version": window.version}, None
        if REFERENCE in meta and REQUESTS not in meta:
            code = reference_error(request, "request")
            raise ProviderFault(code, "请求正文引用无效或未协商", effect="NO_EFFECT")
        if RPC_PAYLOAD in meta:
            budget = meta[RPC_PAYLOAD]
            actions = (self.payload_offer or {}).get("actions", {}).get(spec["name"], {})
            if (
                "result" not in actions.get(action, ())
                or not isinstance(budget, dict)
                or budget.keys() - {"admission_generation"} != {"version", "result"}
                or not isinstance(budget.get("admission_generation", "inline"), str)
                or not budget.get("admission_generation", "inline")
                or type(budget["version"]) is not int
                or budget["version"] != VERSION
                or type(budget["result"]) is not int
                or budget["result"] < -1
            ):
                raise ProviderFault("INVALID_ARGUMENT", "结果预算无效", effect="NO_EFFECT")
        if REQUESTS in meta:
            actions = (self.payload_offer or {}).get("actions", {}).get(spec["name"], {})
            try:
                arguments = await receive_request(
                    request, self.endpoint, "request" in actions.get(action, ()), self.request_bytes
                )
            except RemoteError as exc:
                raise ProviderFault(exc.code, str(exc), effect="NO_EFFECT") from exc
            except (OSError, MemoryError) as exc:
                raise ProviderFault(
                    "MAPPING_RESOURCE_EXHAUSTED", "请求映射不可用", effect="NO_EFFECT"
                ) from exc
            except (ValueError, TypeError, KeyError, RecursionError) as exc:
                raise ProviderFault("INVALID_ARGUMENT", "请求解码失败", effect="NO_EFFECT") from exc
            if (
                context.deadline is not None
                and asyncio.get_running_loop().time() >= context.deadline
            ):
                raise ProviderFault("TIMED_OUT", "请求解码已超时", effect="NO_EFFECT")
        else:
            arguments = decode_payload(request.opaque_payload)
        with (
            self.results.bind_budget(request, self.endpoint.max_bytes),
            handling(context.invocation_id),
        ):
            result = self.invoke_handler(context, action, arguments)
            if inspect.isawaitable(result):
                result = await result
        if not isinstance(result, ProviderResult):
            raise TypeError("handler 必须显式返回 ProviderResult")
        return {"reported_effect": result.reported_effect}, encode_payload(result.value)
