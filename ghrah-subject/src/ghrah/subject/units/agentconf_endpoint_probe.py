# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""在 Subject 内探测已保存的模型端点。"""

from __future__ import annotations

import asyncio
import errno
import json
import math
from dataclasses import dataclass
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

import aiohttp
from agentconf.models import ModelEndpoint, Provider
from ghrah.mcp.probe import DEFAULT_PROBE_TIMEOUT_MS, MAX_PROBE_TIMEOUT_MS, MIN_PROBE_TIMEOUT_MS
from ghrah.mcp.spec import DEFAULT_MAX_RESULT_BYTES
from ghrah.protocol.agentconf_control import AgentconfEndpointProbeStep, AgentconfEndpointProbeView


@dataclass(frozen=True)
class _Inference:
    path: str
    params: dict[str, object]
    result_field: str


_MESSAGES = [{"role": "user", "content": "Reply with OK."}]
_INFERENCE = {
    "openai.chat_completions": _Inference(
        "chat/completions", {"messages": _MESSAGES, "max_tokens": 16}, "choices"
    ),
    "openai.responses": _Inference(
        "responses", {"input": "Reply with OK.", "max_output_tokens": 32}, "output"
    ),
    "openai.embeddings": _Inference("embeddings", {"input": "ping"}, "data"),
    "anthropic.messages": _Inference(
        "messages", {"messages": _MESSAGES, "max_tokens": 16}, "content"
    ),
}
_AUTH_REJECTED = {401, 403}


@dataclass(frozen=True)
class _Reply:
    http_status: int | None
    headers_ms: int
    ms: int
    data: object = None
    error: tuple[str, str] | None = None


def _elapsed(start: float) -> int:
    return round((monotonic() - start) * 1000)


def _skip(detail: str) -> AgentconfEndpointProbeStep:
    return AgentconfEndpointProbeStep(status="skip", detail=detail, ms=0)


def _failure(problem: tuple[str, str], ms: int) -> AgentconfEndpointProbeStep:
    code, detail = problem
    return AgentconfEndpointProbeStep(status="fail", detail=detail, ms=ms, code=code)


async def _get_reply(
    session: aiohttp.ClientSession,
    url: str,
    deadline: float,
    body: dict[str, object] | None = None,
) -> _Reply:
    start = monotonic()
    http_status = None
    headers_ms = 0
    data = None
    error = None
    try:
        async with (
            asyncio.timeout_at(deadline),
            session.request(
                "GET" if body is None else "POST", url, json=body, allow_redirects=False
            ) as response,
        ):
            http_status, headers_ms = response.status, _elapsed(start)
            if 200 <= http_status < 300:
                if (response.content_length or 0) > DEFAULT_MAX_RESULT_BYTES:
                    error = ("response_too_large", "上游响应超过大小上限")
                elif response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    error = ("invalid_response", "上游返回了不受支持的响应编码")
                else:
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        if len(raw) + len(chunk) > DEFAULT_MAX_RESULT_BYTES:
                            error = ("response_too_large", "上游响应超过大小上限")
                            break
                        raw.extend(chunk)
                    if error is None:
                        try:
                            data = json.loads(raw)
                        except ValueError, RecursionError:
                            error = ("invalid_response", "上游返回的内容不是有效 JSON")
    except TimeoutError:
        error = ("timeout", "上游服务响应超时")
    except aiohttp.ClientConnectorDNSError:
        error = ("dns_failed", "无法解析上游服务域名")
    except aiohttp.ClientSSLError:
        error = ("tls_failed", "与上游服务建立 TLS 连接失败")
    except aiohttp.ClientConnectorError as exc:
        error = (
            ("connection_refused", "上游服务拒绝连接")
            if exc.errno == errno.ECONNREFUSED
            else ("connection_failed", "无法连接到上游服务")
        )
    except TypeError, ValueError:
        error = ("invalid_connection", "保存的上游服务地址或请求头无效")
    except aiohttp.ClientError, OSError:
        error = ("connection_failed", "无法完成与上游服务的 HTTP 通信")
    # 仅从固定文案生成诊断。上游正文、响应头、URL 和异常文本可能回显凭据。
    return _Reply(http_status, headers_ms, _elapsed(start), data, error)


def _auth(reply: _Reply, previous: AgentconfEndpointProbeStep) -> AgentconfEndpointProbeStep:
    status = reply.http_status
    if status in _AUTH_REJECTED:
        detail = "上游服务拒绝鉴权，请检查保存的 Key 和访问权限"
        return _failure(("auth_rejected", f"{detail}（HTTP {status}）"), reply.headers_ms)
    if status is not None and 200 <= status < 300 and previous.status != "pass":
        return AgentconfEndpointProbeStep(
            status="pass", detail="上游服务接受了请求", ms=reply.headers_ms
        )
    return previous


def _check_payload(
    reply: _Reply, kind: Literal["models", "infer"], field: str
) -> AgentconfEndpointProbeStep:
    if reply.error is not None:
        return _failure(reply.error, reply.ms)
    status = reply.http_status
    if kind == "models" and status in (404, 405, 501):
        return AgentconfEndpointProbeStep(
            status="skip", detail=f"上游服务未提供模型列表（HTTP {status}）", ms=reply.ms
        )
    if kind == "infer" and status == 404:
        return _failure(("model_not_found", "推理接口或已保存模型不存在（HTTP 404）"), reply.ms)
    if status is None or not 200 <= status < 300:
        detail = f"上游服务返回 HTTP {status}"
        if status in _AUTH_REJECTED:
            return _failure(("auth_rejected", f"{detail}，请检查 Key 和访问权限"), reply.ms)
        return _failure(("upstream_http_error", detail), reply.ms)

    if not isinstance(reply.data, dict) or reply.data.get("error") is not None:
        return _failure(("invalid_response", "上游响应未包含成功结果"), reply.ms)
    items = reply.data.get(field)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        return _failure(("invalid_response", "上游响应缺少预期的数据"), reply.ms)
    if kind == "infer" and not items:
        return _failure(("invalid_response", "推理响应没有结果"), reply.ms)
    if kind == "models" and not all(
        isinstance(item.get("id"), str) and item["id"] for item in items
    ):
        return _failure(("invalid_response", "上游模型列表包含无效的模型标识"), reply.ms)
    detail = "已读取模型列表" if kind == "models" else "已完成最小推理请求"
    return AgentconfEndpointProbeStep(status="pass", detail=detail, ms=reply.ms)


async def probe_saved_endpoint(
    endpoint: ModelEndpoint, provider: Provider
) -> AgentconfEndpointProbeView:
    """用保存的服务地址和凭据发出模型列表与最小推理请求。"""
    start = monotonic()
    api_format = endpoint.api_format
    anthropic = api_format == "anthropic.messages"
    unsupported = _skip("暂不支持探测此 API 格式")
    if not anthropic and not api_format.startswith("openai."):
        return AgentconfEndpointProbeView(
            net=unsupported, auth=unsupported, models=unsupported, infer=unsupported, total_ms=0
        )

    raw_url: str = provider.base_url.get_secret_value()
    base_url = urlsplit(raw_url)
    auth = _skip("上游响应未确认鉴权结果")
    models = infer = _skip("未连接到上游服务")
    if base_url.scheme not in {"http", "https"}:
        net = _failure(("invalid_connection", "探测需要 HTTP 或 HTTPS 服务地址"), 0)
        return AgentconfEndpointProbeView(
            net=net, auth=auth, models=models, infer=infer, total_ms=0
        )

    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if anthropic:
        headers["anthropic-version"] = "2023-06-01"
    if provider.api_key and (key := provider.api_key.get_secret_value()):
        if anthropic:
            headers["x-api-key"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
            base_url = base_url._replace(netloc=base_url.netloc.rsplit("@", 1)[-1])

    options = provider.connection_options.get_secret_value()
    timeout = options.get("timeout")
    timeout_s = DEFAULT_PROBE_TIMEOUT_MS / 1000
    if type(timeout) is int or (type(timeout) is float and math.isfinite(timeout)):
        timeout_s = min(MAX_PROBE_TIMEOUT_MS / 1000, max(MIN_PROBE_TIMEOUT_MS / 1000, timeout))
    deadline = asyncio.get_running_loop().time() + timeout_s

    prefix = base_url.path.rstrip("/")
    if anthropic and not prefix.endswith("/v1"):
        prefix += "/v1"

    def url(path: str) -> str:
        return base_url._replace(path=f"{prefix}/{path}", fragment="").geturl()

    async with aiohttp.ClientSession(
        headers=headers,
        cookie_jar=aiohttp.DummyCookieJar(),
        auto_decompress=False,
        timeout=aiohttp.ClientTimeout(total=None),
    ) as session:
        reply = await _get_reply(session, url("models"), deadline)
        if reply.http_status is None and reply.error is not None:
            net = _failure(reply.error, reply.ms)
        else:
            net = AgentconfEndpointProbeStep(
                status="pass", detail="已收到上游 HTTP 响应", ms=reply.headers_ms
            )
            auth = _auth(reply, auth)
            if auth.status == "fail":
                models = infer = _skip("上游服务拒绝鉴权")
            else:
                models = _check_payload(reply, "models", "data")
                inference = _INFERENCE.get(api_format)
                if inference is None:
                    infer = _skip("暂不支持此 API 格式的最小推理请求")
                elif asyncio.get_running_loop().time() >= deadline:
                    infer = _skip("探测时间已用尽")
                else:
                    reply = await _get_reply(
                        session,
                        url(inference.path),
                        deadline,
                        {"model": endpoint.model_name, **inference.params},
                    )
                    auth = _auth(reply, auth)
                    infer = _check_payload(reply, "infer", inference.result_field)

    return AgentconfEndpointProbeView(
        net=net, auth=auth, models=models, infer=infer, total_ms=_elapsed(start)
    )
