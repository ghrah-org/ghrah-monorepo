"""Core 能力权威快照、候选与人工发布的薄门面。"""

import sqlite3
from collections.abc import Callable
from typing import Any

from ghrah.entity import ActionOutcome, CallContext
from ghrah.entity.ability_authority import (
    AbilityCandidateAppendDTO,
    AbilityCandidateBeginDTO,
    AbilityCandidateFinishDTO,
    AbilityCandidateGetDTO,
    AbilityCandidateLookupDTO,
    AbilityPromoteDTO,
    AbilityPromotionGetDTO,
    AbilitySnapshotOpenDTO,
    AbilitySnapshotReadDTO,
    AbilityVersionListDTO,
    AgentEvidenceReadDTO,
)
from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action
from ghrah.routing.facades.base import as_outcome
from ghrah.routing.routes import RouteSpec


class AuthorityFacade:
    """把权威服务的显式结果转成路由 ActionOutcome，并刷新已发布版本副本。"""

    def __init__(self, authority: Any, packages: Callable[[], Any]) -> None:
        """注入权威服务和当前健康包版本读取函数。"""
        self._authority = authority
        self._packages = packages

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出本门面负责的每条动作路由。"""
        return (
            RouteSpec(Action.ABILITY_SNAPSHOT_OPEN, AbilitySnapshotOpenDTO, self.snapshot_open),
            RouteSpec(Action.ABILITY_SNAPSHOT_READ, AbilitySnapshotReadDTO, self.snapshot_read),
            RouteSpec(
                Action.ABILITY_CANDIDATE_BEGIN, AbilityCandidateBeginDTO, self.candidate_begin
            ),
            RouteSpec(
                Action.ABILITY_CANDIDATE_APPEND, AbilityCandidateAppendDTO, self.candidate_append
            ),
            RouteSpec(
                Action.ABILITY_CANDIDATE_FINISH, AbilityCandidateFinishDTO, self.candidate_finish
            ),
            RouteSpec(Action.ABILITY_CANDIDATE_GET, AbilityCandidateGetDTO, self.candidate_get),
            RouteSpec(
                Action.ABILITY_CANDIDATE_LOOKUP, AbilityCandidateLookupDTO, self.candidate_lookup
            ),
            RouteSpec(Action.ABILITY_PROMOTE, AbilityPromoteDTO, self.promote),
            RouteSpec(Action.ABILITY_PROMOTION_GET, AbilityPromotionGetDTO, self.promotion_get),
            RouteSpec(Action.ABILITY_VERSION_LIST, AbilityVersionListDTO, self.version_list),
            RouteSpec(Action.AGENT_EVIDENCE_READ, AgentEvidenceReadDTO, self.evidence_read),
        )

    def _invoke(self, action: Action, arguments: Any) -> ActionOutcome:
        """同步权威调用并映射存储错误。"""
        try:
            self._authority.refresh_packages(self._packages())
            return as_outcome(self._authority.invoke(action.value, arguments.as_wire()), action)
        except sqlite3.Error as exc:
            raise CoreError("STORAGE_UNAVAILABLE", "能力权威数据暂不可用") from exc

    async def snapshot_open(
        self, context: CallContext, arguments: AbilitySnapshotOpenDTO
    ) -> ActionOutcome:
        """打开只读能力快照。"""
        return self._invoke(Action.ABILITY_SNAPSHOT_OPEN, arguments)

    async def snapshot_read(
        self, context: CallContext, arguments: AbilitySnapshotReadDTO
    ) -> ActionOutcome:
        """分页读取只读能力快照。"""
        return self._invoke(Action.ABILITY_SNAPSHOT_READ, arguments)

    async def candidate_begin(
        self, context: CallContext, arguments: AbilityCandidateBeginDTO
    ) -> ActionOutcome:
        """幂等开始候选归档上传。"""
        return self._invoke(Action.ABILITY_CANDIDATE_BEGIN, arguments)

    async def candidate_append(
        self, context: CallContext, arguments: AbilityCandidateAppendDTO
    ) -> ActionOutcome:
        """追加候选归档严格顺序块。"""
        return self._invoke(Action.ABILITY_CANDIDATE_APPEND, arguments)

    async def candidate_finish(
        self, context: CallContext, arguments: AbilityCandidateFinishDTO
    ) -> ActionOutcome:
        """完成候选归档并暂存不可变目录树。"""
        return self._invoke(Action.ABILITY_CANDIDATE_FINISH, arguments)

    async def candidate_get(
        self, context: CallContext, arguments: AbilityCandidateGetDTO
    ) -> ActionOutcome:
        """读取候选身份、基线和差异路径。"""
        return self._invoke(Action.ABILITY_CANDIDATE_GET, arguments)

    async def candidate_lookup(
        self, context: CallContext, arguments: AbilityCandidateLookupDTO
    ) -> ActionOutcome:
        """按幂等请求键查询候选。"""
        return self._invoke(Action.ABILITY_CANDIDATE_LOOKUP, arguments)

    async def promote(self, context: CallContext, arguments: AbilityPromoteDTO) -> ActionOutcome:
        """人工把关后把候选晋级为不可变版本。"""
        return self._invoke(Action.ABILITY_PROMOTE, arguments)

    async def promotion_get(
        self, context: CallContext, arguments: AbilityPromotionGetDTO
    ) -> ActionOutcome:
        """按幂等键读取人工发布结果。"""
        return self._invoke(Action.ABILITY_PROMOTION_GET, arguments)

    async def version_list(
        self, context: CallContext, arguments: AbilityVersionListDTO
    ) -> ActionOutcome:
        """列出全部已发布版本。"""
        return self._invoke(Action.ABILITY_VERSION_LIST, arguments)

    async def evidence_read(
        self, context: CallContext, arguments: AgentEvidenceReadDTO
    ) -> ActionOutcome:
        """只读导出固定执行代规范化证据。"""
        return self._invoke(Action.AGENT_EVIDENCE_READ, arguments)
