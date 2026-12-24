# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""演化提示词经受管模型网关执行。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from ghrah_evolution.core.prompts.chat import ChatMessage
from ghrah_evolution.core.prompts.gateway import GatewayChatFormat
from ghrah_model_gateway import ModelRequest, ModelResult


class _Transport:
    def __init__(self, result: ModelResult) -> None:
        self.result = result
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest, *, invocation_id: str) -> ModelResult:
        del invocation_id
        self.requests.append(request)
        return self.result


def test_gateway_chat_executes_through_managed_gateway(tmp_path: Path) -> None:
    transport = _Transport(
        ModelResult(status="succeeded", output_text='{"ok": true}', model="real-model")
    )
    chat = GatewayChatFormat(
        tmp_path / "gateway.sqlite3", model="configured-model", transport=transport
    )
    response = asyncio.run(
        chat.generate([ChatMessage.system("规则"), ChatMessage.user("待评审轨迹")])
    )
    assert response.text == '{"ok": true}'
    assert response.model == "real-model"
    assert len(transport.requests) == 1
    sent = transport.requests[0]
    assert sent.purpose == "evolution.propose.v1"
    assert sent.system_prompt == "规则"
    assert "待评审轨迹" in sent.user_content


def test_gateway_chat_surfaces_failed_invocation_without_fake_text(tmp_path: Path) -> None:
    transport = _Transport(ModelResult(status="failed"))
    chat = GatewayChatFormat(tmp_path / "gateway.sqlite3", transport=transport)
    try:
        asyncio.run(chat.generate([ChatMessage.system("规则"), ChatMessage.user("材料")]))
    except RuntimeError as exc:
        assert "MODEL_FAILED" in str(exc)
    else:
        raise AssertionError("failed gateway invocation must not return model text")
