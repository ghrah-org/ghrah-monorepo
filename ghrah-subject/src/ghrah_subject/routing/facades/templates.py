"""模板门面只映射输入输出，目录与持久化通过服务访问。"""

from dataclasses import dataclass, fields

from ...entity import template_dto as dto
from ...entity.common import CallContext
from ...entity.persistence import TemplateFilter
from ...service.templates.catalog import TemplateCatalog
from ...service.templates.commands import TemplateCommands
from ...service.templates.queries import TemplateQueries
from ..actions import Action, implements


def _project[T](target: type[T], source: object) -> T:
    # 保持嵌套对象不可变，避免 asdict 把业务对象降成裸映射。
    return target(**{field.name: getattr(source, field.name) for field in fields(target)})


@dataclass(frozen=True, slots=True)
class TemplateFacade:
    queries: TemplateQueries
    catalog: TemplateCatalog
    commands: TemplateCommands

    @implements(Action.LIST)
    async def list(
        self, ctx: CallContext, request: dto.TemplateListInputDTO
    ) -> dto.TemplateListOutputDTO:
        """分页读取模板摘要。"""
        return _project(
            dto.TemplateListOutputDTO, self.queries.list(_project(TemplateFilter, request))
        )

    @implements(Action.GET)
    async def get(
        self, ctx: CallContext, request: dto.TemplateGetInputDTO
    ) -> dto.TemplateGetOutputDTO:
        """读取当前或指定修订的完整模板。"""
        return _project(
            dto.TemplateGetOutputDTO, self.queries.get(request.template_id, request.revision)
        )

    @implements(Action.REVISIONS)
    async def revisions(
        self, ctx: CallContext, request: dto.TemplateRevisionsInputDTO
    ) -> dto.TemplateRevisionsOutputDTO:
        """按修订降序分页读取模板历史。"""
        return _project(
            dto.TemplateRevisionsOutputDTO,
            self.queries.revisions(request.template_id, request.cursor),
        )

    @implements(Action.MEMBERS)
    async def members(
        self, ctx: CallContext, request: dto.TemplateMembersInputDTO
    ) -> dto.TemplateMembersOutputDTO:
        """读取当前或指定修订的成员快照。"""
        return _project(
            dto.TemplateMembersOutputDTO,
            self.queries.members(request.template_id, request.revision),
        )

    @implements(Action.ENDPOINTS)
    async def endpoints(
        self, ctx: CallContext, request: dto.TemplateEndpointsInputDTO
    ) -> dto.TemplateEndpointsOutputDTO:
        """查询可选择的模型端点名称。"""
        return _project(
            dto.TemplateEndpointsOutputDTO, await self.catalog.endpoints(ctx, request.cursor)
        )

    @implements(Action.MEMBER_OPTIONS)
    async def member_options(
        self, ctx: CallContext, request: dto.TemplateMemberOptionsInputDTO
    ) -> dto.TemplateMemberOptionsOutputDTO:
        """分页读取可申请的能力包、版本与成员。"""
        return _project(
            dto.TemplateMemberOptionsOutputDTO,
            await self.catalog.member_options(ctx, request.cursor),
        )

    @implements(Action.CREATE)
    async def create(
        self, ctx: CallContext, request: dto.TemplateCreateInputDTO
    ) -> dto.TemplateCreateOutputDTO:
        """创建模板或读取同一主体的首次回执。"""
        return _project(
            dto.TemplateCreateOutputDTO,
            self.commands.create(ctx.principal, request.request_id, request.config),
        )

    @implements(Action.UPDATE)
    async def update(
        self, ctx: CallContext, request: dto.TemplateUpdateInputDTO
    ) -> dto.TemplateUpdateOutputDTO:
        """按预期修订追加配置快照。"""
        return _project(
            dto.TemplateUpdateOutputDTO,
            self.commands.update(request.template_id, request.expected_revision, request.config),
        )

    @implements(Action.ARCHIVE)
    async def archive(
        self, ctx: CallContext, request: dto.TemplateArchiveInputDTO
    ) -> dto.TemplateArchiveOutputDTO:
        """按预期修订归档模板。"""
        return _project(
            dto.TemplateArchiveOutputDTO,
            self.commands.archive(request.template_id, request.expected_revision),
        )
