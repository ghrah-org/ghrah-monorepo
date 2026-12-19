"""服务仅从这些端口取得类型化快照。"""

from typing import Protocol

from ...entity.common import CallContext
from ...entity.persistence import SummaryPage, TemplateFilter
from ...entity.template_catalog import AbilitySnapshot, EndpointPage
from ...entity.template_config import MemberSnapshot, TemplateDetail


class TemplateReader(Protocol):
    def page(self, filters: TemplateFilter) -> SummaryPage: ...
    def detail(self, template_id: str, revision: int | None) -> TemplateDetail | None: ...
    def members(self, template_id: str, revision: int | None) -> MemberSnapshot | None: ...


class EndpointReader(Protocol):
    async def names(self, ctx: CallContext, cursor: str | None) -> EndpointPage: ...


class AbilityReader(Protocol):
    async def snapshot(self, ctx: CallContext) -> AbilitySnapshot: ...
