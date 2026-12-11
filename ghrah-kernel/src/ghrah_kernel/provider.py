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
from .direct_download import CHANNEL_DELIVERY_TIMEOUT_SECONDS, TRANSPORT
from .endpoint import Endpoint
from .kernel_client import KernelClient
from .payloads import decode_payload, encode_payload
from .protocol import Envelope, ErrorRecord, ProtocolError, decode_envelope, encode_envelope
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


type InvokeHandler = Callable[
    [ProviderContext, str, Any], ProviderResult | Awaitable[ProviderResult]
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
                if len(tasks) >= 64 and request.meta.get("op") != "cancel":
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
            request.meta.get("invocation_id") if request.meta.get("op") == "invoke" else None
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
                data = encode_envelope(reply)
                if len(data) > self.endpoint.max_bytes:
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
            return {"schemes": self.schemes}, None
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
        if op not in ("open", "invoke", "channel"):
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
        result = self.invoke_handler(context, action, decode_payload(request.opaque_payload))
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, ProviderResult):
            raise TypeError("handler 必须显式返回 ProviderResult")
        return {"reported_effect": result.reported_effect}, encode_payload(result.value)
