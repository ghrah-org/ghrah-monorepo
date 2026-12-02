# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""环境说明从系统提示词迁移到请求快照。"""

from __future__ import annotations

from ghrah.ability.builtin.core.operations.conversation import ConversationAbility
from ghrah.ability.builtin.core.operations.end_task import EndTaskAbility
from ghrah.agents.builder import AgentBuilder
from ghrah.types.config_types import AgentConfig


async def _build_agent(**config_kwargs: object) -> list[str]:
    agent = AgentBuilder.from_config(
        AgentConfig(name="a", system_prompt="base prompt", **config_kwargs),  # type: ignore[arg-type]
        abilities=[ConversationAbility(), EndTaskAbility()],
    )
    from unittest.mock import AsyncMock, MagicMock

    from ghrah.chat.content import TextBlock
    from ghrah.chat.response import LLMResponse
    from ghrah.core.message import AgentMessage

    agent._llm = AsyncMock()
    agent._llm.configure_tools = MagicMock()
    agent._llm.generate.return_value = LLMResponse(content_blocks=[TextBlock(text="done")])
    await agent.receive(AgentMessage(sender="user", recipient="a", content="question"))
    messages = agent._llm.generate.await_args.args[0]
    return [m.text or "" for m in messages if m.source == "assembly:snapshot"]


class TestEnvironmentInjection:
    async def test_default_off_no_injection(self) -> None:
        """开关默认关：system_prompt 原样（零隐式）。"""
        system_texts = await _build_agent()
        assert system_texts == []

    async def test_injection_on_appends_snapshot(self) -> None:
        """开关开启 + 快照齐备 → [Environment] 写入请求快照。"""
        system_texts = await _build_agent(
            environment_context_injection=True,
            environment_info={
                "deployment": "subject-mounted",
                "workspace_root": "/ws",
                "allowed_roots": ["/ws", "/data"],
                "hitl_timeout": 300,
            },
        )
        assert len(system_texts) == 1
        text = system_texts[0]
        assert "[Environment]" in text
        assert "deployment: subject-mounted" in text
        assert "workspace_root: /ws" in text
        assert "allowed_roots:" in text
        assert "- /ws" in text
        assert "- /data" in text
        assert "hitl_timeout: 300s" in text
        assert "base prompt" not in text

    async def test_injection_missing_snapshot_skipped(self) -> None:
        """开关开启但快照缺失 → 跳过注入（不崩、prompt 原样）。"""
        system_texts = await _build_agent(environment_context_injection=True)
        assert system_texts == []

    async def test_injection_standalone_deployment(self) -> None:
        """deployment 缺省 → 渲染 standalone。"""
        system_texts = await _build_agent(
            environment_context_injection=True,
            environment_info={"hitl_timeout": 60},
        )
        text = system_texts[0]
        assert "deployment: standalone" in text
        assert "hitl_timeout: 60s" in text
        # 无 allowed_roots 时不渲染该行
        assert "allowed_roots:" not in text

    async def test_injection_degraded_timeout_only_with_limit(self) -> None:
        """熔断 limit=0（禁用）→ 不渲染熔断两行；非零才渲染。"""
        off = await _build_agent(
            environment_context_injection=True,
            environment_info={"hitl_timeout": 300, "hitl_consecutive_timeout_limit": 0},
        )
        assert "hitl_consecutive_timeout_limit" not in off[0]

        on = await _build_agent(
            environment_context_injection=True,
            environment_info={
                "hitl_timeout": 300,
                "hitl_consecutive_timeout_limit": 3,
                "hitl_degraded_timeout": 30,
            },
        )
        text = on[0]
        assert "hitl_consecutive_timeout_limit: 3" in text
        assert "hitl_degraded_timeout: 30s" in text
