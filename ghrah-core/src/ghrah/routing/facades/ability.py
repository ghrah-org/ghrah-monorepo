"""能力目录与能力导入的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.ability import (
    CatalogGroupsDTO,
    CatalogImportStatusDTO,
    CatalogListDTO,
    CatalogMemberDTO,
    CatalogProfileDTO,
    CatalogReloadDTO,
    ImportAbortDTO,
    ImportAppendDTO,
    ImportBeginDTO,
    ImportFinishDTO,
)
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class AbilityFacade:
    """只转调 AbilityManagement 的目录与导入能力，不承载业务规则。"""

    def __init__(self, abilities: Any) -> None:
        """注入已有能力管理服务。"""
        self._abilities = abilities

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出本门面负责的每条动作路由。"""
        return (
            RouteSpec(Action.CATALOG_LIST, CatalogListDTO, self.catalog_list),
            RouteSpec(Action.CATALOG_GROUPS, CatalogGroupsDTO, self.catalog_groups),
            RouteSpec(Action.CATALOG_MEMBER, CatalogMemberDTO, self.catalog_member),
            RouteSpec(Action.CATALOG_PROFILE, CatalogProfileDTO, self.catalog_profile),
            RouteSpec(Action.CATALOG_RELOAD, CatalogReloadDTO, self.catalog_reload),
            RouteSpec(
                Action.CATALOG_IMPORT_STATUS,
                CatalogImportStatusDTO,
                self.catalog_import_status,
            ),
            RouteSpec(Action.IMPORT_BEGIN, ImportBeginDTO, self.import_begin),
            RouteSpec(Action.IMPORT_APPEND, ImportAppendDTO, self.import_append),
            RouteSpec(Action.IMPORT_FINISH, ImportFinishDTO, self.import_finish),
            RouteSpec(Action.IMPORT_ABORT, ImportAbortDTO, self.import_abort),
        )

    async def _import(
        self,
        action: Action,
        context: CallContext,
        arguments: (
            CatalogImportStatusDTO
            | ImportBeginDTO
            | ImportAppendDTO
            | ImportFinishDTO
            | ImportAbortDTO
        ),
    ):
        owner = context.caller_domain_id or context.session_id
        return as_outcome(
            await self._abilities.import_action(owner, action.value, arguments.as_wire()), action
        )

    async def catalog_list(self, context: CallContext, arguments: CatalogListDTO) -> ActionOutcome:
        """读取能力目录列表。"""
        return as_outcome(
            self._abilities.catalog.catalog_list(**arguments.as_wire()), Action.CATALOG_LIST
        )

    async def catalog_groups(
        self, context: CallContext, arguments: CatalogGroupsDTO
    ) -> ActionOutcome:
        """读取能力目录分组。"""
        return as_outcome(
            self._abilities.catalog.catalog_groups(**arguments.as_wire()), Action.CATALOG_GROUPS
        )

    async def catalog_member(
        self, context: CallContext, arguments: CatalogMemberDTO
    ) -> ActionOutcome:
        """读取一个目录成员的说明。"""
        return as_outcome(
            self._abilities.catalog.catalog_member(**arguments.as_wire()), Action.CATALOG_MEMBER
        )

    async def catalog_profile(
        self, context: CallContext, arguments: CatalogProfileDTO
    ) -> ActionOutcome:
        """读取一个能力包或成员配置档。"""
        return as_outcome(
            self._abilities.catalog.catalog_profile(**arguments.as_wire()), Action.CATALOG_PROFILE
        )

    async def catalog_reload(
        self, context: CallContext, arguments: CatalogReloadDTO
    ) -> ActionOutcome:
        """重新装载能力目录。"""
        return as_outcome(
            self._abilities.catalog.catalog_reload(**arguments.as_wire()), Action.CATALOG_RELOAD
        )

    async def catalog_import_status(
        self, context: CallContext, arguments: CatalogImportStatusDTO
    ) -> ActionOutcome:
        """读取当前导入事务状态。"""
        return await self._import(Action.CATALOG_IMPORT_STATUS, context, arguments)

    async def import_begin(self, context: CallContext, arguments: ImportBeginDTO) -> ActionOutcome:
        """开始一次能力包导入。"""
        return await self._import(Action.IMPORT_BEGIN, context, arguments)

    async def import_append(
        self, context: CallContext, arguments: ImportAppendDTO
    ) -> ActionOutcome:
        """向导入事务追加数据块。"""
        return await self._import(Action.IMPORT_APPEND, context, arguments)

    async def import_finish(
        self, context: CallContext, arguments: ImportFinishDTO
    ) -> ActionOutcome:
        """校验并完成能力包导入。"""
        return await self._import(Action.IMPORT_FINISH, context, arguments)

    async def import_abort(self, context: CallContext, arguments: ImportAbortDTO) -> ActionOutcome:
        """中止并清理能力包导入。"""
        return await self._import(Action.IMPORT_ABORT, context, arguments)
