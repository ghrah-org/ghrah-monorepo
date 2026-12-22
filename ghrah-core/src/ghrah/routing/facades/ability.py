"""能力目录与能力导入的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
    management,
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
    """将每个动作直接交给对应的应用服务。"""

    def __init__(self, *, catalog: Any, access: Any, members: Any, importer: Any) -> None:
        """注入同一能力库的目录、授权、实例成员与上传服务。"""
        self._catalog = catalog
        self._access = access
        self._members = members
        self._importer = importer

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出本门面负责的每条动作路由。"""
        return (
            RouteSpec(Action.ABILITY_BIND, management.AbilityBindDTO, self.ability_bind),
            RouteSpec(
                Action.ABILITY_BINDINGS, management.AbilityBindingsDTO, self.ability_bindings
            ),
            RouteSpec(
                Action.ABILITY_BINDINGS_REPLACE,
                management.AbilityBindingsReplaceDTO,
                self.ability_bindings_replace,
            ),
            RouteSpec(Action.ABILITY_GRANT, management.AbilityGrantDTO, self.ability_grant),
            RouteSpec(
                Action.ABILITY_HOST_CONFIGURE,
                management.AbilityHostConfigureDTO,
                self.ability_host_configure,
            ),
            RouteSpec(Action.ABILITY_INSPECT, management.AbilityInspectDTO, self.ability_inspect),
            RouteSpec(
                Action.ABILITY_MEMBERS_UPDATE,
                management.AbilityMembersUpdateDTO,
                self.ability_members_update,
            ),
            RouteSpec(Action.ABILITY_REVOKE, management.AbilityRevokeDTO, self.ability_revoke),
            RouteSpec(Action.ABILITY_UNBIND, management.AbilityUnbindDTO, self.ability_unbind),
            RouteSpec(Action.AGENT_LIST, management.AgentListDTO, self.agent_list),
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

    async def catalog_list(self, context: CallContext, arguments: CatalogListDTO) -> ActionOutcome:
        """读取能力目录列表。"""
        return as_outcome(self._catalog.catalog_list(**arguments.as_wire()), Action.CATALOG_LIST)

    async def catalog_groups(
        self, context: CallContext, arguments: CatalogGroupsDTO
    ) -> ActionOutcome:
        """读取能力目录分组。"""
        return as_outcome(
            self._catalog.catalog_groups(**arguments.as_wire()), Action.CATALOG_GROUPS
        )

    async def catalog_member(
        self, context: CallContext, arguments: CatalogMemberDTO
    ) -> ActionOutcome:
        """读取一个目录成员的说明。"""
        return as_outcome(
            self._catalog.catalog_member(**arguments.as_wire()), Action.CATALOG_MEMBER
        )

    async def catalog_profile(
        self, context: CallContext, arguments: CatalogProfileDTO
    ) -> ActionOutcome:
        """读取一个能力包或成员配置档。"""
        return as_outcome(
            self._catalog.catalog_profile(**arguments.as_wire()), Action.CATALOG_PROFILE
        )

    async def catalog_reload(
        self, context: CallContext, arguments: CatalogReloadDTO
    ) -> ActionOutcome:
        """重新装载能力目录。"""
        return as_outcome(
            self._catalog.catalog_reload(**arguments.as_wire()), Action.CATALOG_RELOAD
        )

    async def catalog_import_status(
        self, context: CallContext, arguments: CatalogImportStatusDTO
    ) -> ActionOutcome:
        """读取当前导入事务状态。"""
        return as_outcome(self._importer.status(), Action.CATALOG_IMPORT_STATUS)

    async def import_begin(self, context: CallContext, arguments: ImportBeginDTO) -> ActionOutcome:
        """开始一次能力包导入。"""
        return as_outcome(
            self._importer.begin(
                context.caller_domain_id or context.session_id, **arguments.as_wire()
            ),
            Action.IMPORT_BEGIN,
        )

    async def import_append(
        self, context: CallContext, arguments: ImportAppendDTO
    ) -> ActionOutcome:
        """向导入事务追加数据块。"""
        return as_outcome(
            self._importer.append(
                context.caller_domain_id or context.session_id, **arguments.as_wire()
            ),
            Action.IMPORT_APPEND,
        )

    async def import_finish(
        self, context: CallContext, arguments: ImportFinishDTO
    ) -> ActionOutcome:
        """校验并完成能力包导入。"""
        return as_outcome(
            await self._importer.finish(
                context.caller_domain_id or context.session_id, **arguments.as_wire()
            ),
            Action.IMPORT_FINISH,
        )

    async def import_abort(self, context: CallContext, arguments: ImportAbortDTO) -> ActionOutcome:
        """中止并清理能力包导入。"""
        return as_outcome(
            self._importer.abort(
                context.caller_domain_id or context.session_id, **arguments.as_wire()
            ),
            Action.IMPORT_ABORT,
        )

    async def ability_bind(
        self, context: CallContext, arguments: management.AbilityBindDTO
    ) -> ActionOutcome:
        """绑定工具名。"""
        return as_outcome(
            self._access.bind(**arguments.as_wire()),
            Action.ABILITY_BIND,
        )

    async def ability_bindings(
        self, context: CallContext, arguments: management.AbilityBindingsDTO
    ) -> ActionOutcome:
        """读取默认绑定。"""
        return as_outcome(
            self._access.binding_snapshot(**arguments.as_wire()),
            Action.ABILITY_BINDINGS,
        )

    async def ability_bindings_replace(
        self, context: CallContext, arguments: management.AbilityBindingsReplaceDTO
    ) -> ActionOutcome:
        """替换默认绑定。"""
        return as_outcome(
            self._access.replace_bindings(**arguments.as_wire()),
            Action.ABILITY_BINDINGS_REPLACE,
        )

    async def ability_grant(
        self, context: CallContext, arguments: management.AbilityGrantDTO
    ) -> ActionOutcome:
        """授予能力。"""
        return as_outcome(
            self._access.grant(**arguments.as_wire()),
            Action.ABILITY_GRANT,
        )

    async def ability_host_configure(
        self, context: CallContext, arguments: management.AbilityHostConfigureDTO
    ) -> ActionOutcome:
        """配置受托宿主。"""
        return as_outcome(
            self._access.configure_host(**arguments.as_wire()),
            Action.ABILITY_HOST_CONFIGURE,
        )

    async def ability_inspect(
        self, context: CallContext, arguments: management.AbilityInspectDTO
    ) -> ActionOutcome:
        """检查能力授权。"""
        return as_outcome(
            self._access.inspect(**arguments.as_wire()),
            Action.ABILITY_INSPECT,
        )

    async def ability_members_update(
        self, context: CallContext, arguments: management.AbilityMembersUpdateDTO
    ) -> ActionOutcome:
        """更新实例成员。"""
        return as_outcome(
            self._members.update_members(**arguments.as_wire()),
            Action.ABILITY_MEMBERS_UPDATE,
        )

    async def ability_revoke(
        self, context: CallContext, arguments: management.AbilityRevokeDTO
    ) -> ActionOutcome:
        """撤销能力。"""
        return as_outcome(
            self._access.revoke(**arguments.as_wire()),
            Action.ABILITY_REVOKE,
        )

    async def ability_unbind(
        self, context: CallContext, arguments: management.AbilityUnbindDTO
    ) -> ActionOutcome:
        """解除工具名绑定。"""
        return as_outcome(
            self._access.unbind(**arguments.as_wire()),
            Action.ABILITY_UNBIND,
        )

    async def agent_list(
        self, context: CallContext, arguments: management.AgentListDTO
    ) -> ActionOutcome:
        """列出可授权的实例。"""
        return as_outcome(
            self._access.agent_list(**arguments.as_wire()),
            Action.AGENT_LIST,
        )
