"""服务仅从这些端口取得类型化快照。"""

from collections.abc import Callable
from typing import Protocol

from ...entity.common import CallContext
from ...entity.persistence import CreationKey, SummaryPage, TemplateFilter
from ...entity.template_catalog import AbilitySnapshot, EndpointPage
from ...entity.template_config import MemberSnapshot, TemplateDetail, TemplateWrite


class TemplateReader(Protocol):
    def page(self, filters: TemplateFilter) -> SummaryPage: ...
    def detail(self, template_id: str, revision: int | None) -> TemplateDetail | None: ...
    def members(self, template_id: str, revision: int | None) -> MemberSnapshot | None: ...


class EndpointReader(Protocol):
    async def names(self, ctx: CallContext, cursor: str | None) -> EndpointPage: ...


class AbilityReader(Protocol):
    async def snapshot(self, ctx: CallContext) -> AbilitySnapshot: ...


class TemplateWriter(Protocol):
    """存储负责同一事务中的读取和提交，服务回调只决定写入内容。"""

    def create_once(
        self, key: CreationKey, decide: Callable[[bool], TemplateDetail]
    ) -> TemplateWrite: ...
    def revise(
        self, template_id: str, decide: Callable[[TemplateDetail], TemplateDetail]
    ) -> TemplateWrite: ...
    def archive(
        self, template_id: str, decide: Callable[[TemplateDetail], TemplateDetail | None]
    ) -> TemplateWrite: ...
