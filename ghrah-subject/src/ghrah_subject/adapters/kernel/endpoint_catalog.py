"""只通过受信 Agentconf 服务读取模型端点名称。"""

from dataclasses import dataclass

from ghrah_kernel.kernel_client import KernelClient

from ...entity.common import CallContext
from ...entity.template_catalog import EndpointPage
from ...entity.template_config import is_endpoint_name
from .catalog_rpc import catalog_session


@dataclass(frozen=True, slots=True)
class RemoteEndpoints:
    caller: KernelClient
    target: str
    formats: tuple[str, ...]

    async def names(self, ctx: CallContext, cursor: str | None) -> EndpointPage:
        """只解码目录名称和续页标记，不携带连接配置。"""
        action = "model_endpoint_names"
        query = {} if cursor is None else {"cursor": cursor}
        if self.formats:
            query["api_formats"] = list(self.formats)
        async with catalog_session(self.caller, self.target, [action], ctx) as session:
            data = await session.read(action, query)
            items, after = data["items"], data["next_cursor"]
            if not isinstance(items, list) or (after is not None and not isinstance(after, str)):
                raise ValueError("端点目录页无效")
            names = tuple(item["name"] for item in items)
            if any(
                not isinstance(name, str) or not is_endpoint_name(name) or name <= (cursor or "")
                for name in names
            ):
                raise ValueError("端点目录名称或游标无效")
            return EndpointPage(names, after)
