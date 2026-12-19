"""打开本地 Agentconf 的只读接口。"""

import asyncio
from dataclasses import dataclass
from pathlib import Path

from agentconf import AgentsConfig

from ..entity.common import CallContext, SubjectError
from ..entity.template_catalog import EndpointPage


@dataclass(frozen=True, slots=True)
class LocalEndpoints:
    path: Path | None
    formats: tuple[str, ...]

    def _load(self) -> EndpointPage:
        with AgentsConfig(self.path, read_only=True) as client:
            return EndpointPage(
                tuple(
                    item.name
                    for item in client.list_model_endpoints(model_type="llm")
                    if not self.formats or item.api_format in self.formats
                ),
                None,
            )

    async def names(self, ctx: CallContext, cursor: str | None) -> EndpointPage:
        """只返回匹配的模型端点名称。"""
        try:
            async with asyncio.timeout_at(ctx.deadline):
                return await asyncio.to_thread(self._load)
        except Exception as exc:
            raise SubjectError("PROVIDER_UNAVAILABLE", "无法读取 Agentconf 模型端点") from exc
