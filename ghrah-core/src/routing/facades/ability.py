"""能力目录与能力导入的薄门面。"""

from typing import Any

from entity import (
    ActionOutcome,
    CallContext,
)

from routing.actions import Action
from routing.codec import RawArguments
from routing.facades.base import as_outcome
from routing.routes import RouteSpec


class AbilityFacade:
    """只转调 AbilityManagement 的目录与导入能力，不承载业务规则。"""

    def __init__(self, abilities: Any) -> None:
        """注入已有能力管理服务。"""
        self._abilities = abilities

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出本门面负责的每条动作路由。"""
        return (
            RouteSpec(Action.CATALOG_LIST, RawArguments, self.catalog_list),
            RouteSpec(Action.CATALOG_GROUPS, RawArguments, self.catalog_groups),
            RouteSpec(Action.CATALOG_MEMBER, RawArguments, self.catalog_member),
            RouteSpec(Action.CATALOG_PROFILE, RawArguments, self.catalog_profile),
            RouteSpec(Action.CATALOG_RELOAD, RawArguments, self.catalog_reload),
            RouteSpec(Action.CATALOG_IMPORT_STATUS, RawArguments, self.catalog_import_status),
            RouteSpec(Action.IMPORT_BEGIN, RawArguments, self.import_begin),
            RouteSpec(Action.IMPORT_APPEND, RawArguments, self.import_append),
            RouteSpec(Action.IMPORT_FINISH, RawArguments, self.import_finish),
            RouteSpec(Action.IMPORT_ABORT, RawArguments, self.import_abort),
        )

    async def _import(self, action: Action, context: CallContext, arguments: RawArguments):
        owner = context.caller_domain_id or context.session_id
        return as_outcome(
            await self._abilities.import_action(owner, action.value, dict(arguments.values))
        )

    async def catalog_list(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """读取能力目录列表。"""
        return self._abilities.catalog.catalog_list(**dict(arguments.values))

    async def catalog_groups(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """读取能力目录分组。"""
        return self._abilities.catalog.catalog_groups(**dict(arguments.values))

    async def catalog_member(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """读取一个目录成员的说明。"""
        return self._abilities.catalog.catalog_member(**dict(arguments.values))

    async def catalog_profile(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """读取一个能力包或成员配置档。"""
        return self._abilities.catalog.catalog_profile(**dict(arguments.values))

    async def catalog_reload(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """重新装载能力目录。"""
        return self._abilities.catalog.catalog_reload(**dict(arguments.values))

    async def catalog_import_status(
        self, context: CallContext, arguments: RawArguments
    ) -> ActionOutcome:
        """读取当前导入事务状态。"""
        return await self._import(Action.CATALOG_IMPORT_STATUS, context, arguments)

    async def import_begin(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """开始一次能力包导入。"""
        return await self._import(Action.IMPORT_BEGIN, context, arguments)

    async def import_append(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """向导入事务追加数据块。"""
        return await self._import(Action.IMPORT_APPEND, context, arguments)

    async def import_finish(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """校验并完成能力包导入。"""
        return await self._import(Action.IMPORT_FINISH, context, arguments)

    async def import_abort(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """中止并清理能力包导入。"""
        return await self._import(Action.IMPORT_ABORT, context, arguments)
