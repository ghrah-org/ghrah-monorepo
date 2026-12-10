# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轮次与审批查询能力。"""

from __future__ import annotations

from typing import Any

from ghrah.protocol.interface import Handler
from ghrah.protocol.problem import Problem, ProblemCode
from ghrah.protocol.views.core import (
    HitlRequestListView,
    HitlRequestView,
    TurnAbortView,
    TurnListView,
    TurnPauseView,
    TurnRollbackPreviewView,
    TurnRollbackView,
    TurnView,
)
from ghrah.protocol.views.observer_room import TurnDetailView, TurnNodesPage

from ghrah.core.api.errors import CoreApiError
from ghrah.core.api.handlers.session_write import resolve_agent_name
from ghrah.core.api.interfaces import (
    HitlGetRequest,
    HitlListRequest,
    TurnAbortRequest,
    TurnGetRequest,
    TurnListRequest,
    TurnNodesPageRequest,
    TurnPauseRequest,
    TurnResumeRequest,
    TurnRollbackPreviewRequest,
    TurnRollbackRequest,
)
from ghrah.core.read.queries import InvalidTurnNodeCursorError, TurnQueries
from ghrah.core.units.registry import RuntimeRegistry

_ROLLBACK_CODES = {
    "turn_not_found": ProblemCode.NOT_FOUND,
    "rollback_target_not_found": ProblemCode.NOT_FOUND,
    "turn_active": ProblemCode.BUSY,
    "session_has_active_turn": ProblemCode.BUSY,
    "turn_busy": ProblemCode.BUSY,
    "already_rolled_back": ProblemCode.CONFLICT,
    "rollback_conflict": ProblemCode.CONFLICT,
}


def make_turn_handlers(store: TurnQueries, agents: RuntimeRegistry) -> dict[str, Handler]:
    """将轮次操作装入端口处理器表。"""

    async def get(request: TurnGetRequest) -> TurnView:
        view = await store.turn(agent_id=request.agent_id, turn_id=request.turn_id)
        if view is None:
            raise CoreApiError(
                Problem.make(ProblemCode.NOT_FOUND, capability="turns.get", detail="Turn not found")
            )
        return view

    async def detail(request: TurnGetRequest) -> TurnDetailView:
        view = await store.detail(agent_id=request.agent_id, turn_id=request.turn_id)
        if view is None:
            raise CoreApiError(
                Problem.make(
                    ProblemCode.NOT_FOUND, capability="turns.detail", detail="Turn not found"
                )
            )
        return view

    async def nodes_page(request: TurnNodesPageRequest) -> TurnNodesPage:
        capability = "turns.nodes_page"
        try:
            view = await store.nodes_page(
                agent_id=request.agent_id,
                turn_id=request.turn_id,
                before_node_id=request.before_node_id,
                limit=request.limit,
            )
        except InvalidTurnNodeCursorError as exc:
            raise CoreApiError(
                Problem.make(ProblemCode.INVALID_ARGUMENT, capability=capability, detail=str(exc))
            ) from exc
        if view is None:
            raise CoreApiError(
                Problem.make(ProblemCode.NOT_FOUND, capability=capability, detail="Turn not found")
            )
        return view

    async def list_turns(request: TurnListRequest) -> TurnListView:
        return await store.turns(
            agent_id=request.agent_id,
            session_id=request.session_id,
            status=request.status,
            limit=request.limit,
        )

    async def resolve_turn_agent(agent_id: str, capability: str) -> str:
        try:
            return await resolve_agent_name(agents, agent_id, running_only=True)
        except CoreApiError as exc:
            if exc.problem.code != ProblemCode.NOT_FOUND:
                raise
            raise offline(capability) from exc

    def offline(capability: str) -> CoreApiError:
        return CoreApiError(
            Problem.make(
                ProblemCode.FAILED_PRECONDITION,
                capability=capability,
                detail="agent_not_online",
            )
        )

    async def call_rollback(
        request: TurnRollbackRequest, *, capability: str, dry_run: bool
    ) -> dict[str, Any]:
        name = await resolve_turn_agent(request.agent_id, capability)
        result = await agents.try_dispatch_command(
            command="turn_rollback",
            payload={**request.model_dump(), "agent_name": name, "dry_run": dry_run},
        )
        if result is None:
            raise offline(capability)
        if not result.get("success"):
            reason = str(result.get("error") or "rejected")
            raise CoreApiError(
                Problem.make(
                    _ROLLBACK_CODES.get(reason, ProblemCode.FAILED_PRECONDITION),
                    capability=capability,
                    detail=reason,
                    details=result.get("details"),
                )
            )
        return dict(result["data"])

    async def abort(request: TurnAbortRequest) -> TurnAbortView:
        capability = "turns.abort"
        name = await resolve_turn_agent(request.agent_id, capability)
        result = await agents.try_dispatch_command(
            command="turn_abort", payload={**request.model_dump(), "agent_name": name}
        )
        if result is None:
            raise offline(capability)
        if not result.get("success"):
            detail = str(result.get("error") or "rejected")
            code = (
                ProblemCode.NOT_FOUND
                if detail == "turn_not_found"
                else ProblemCode.FAILED_PRECONDITION
            )
            raise CoreApiError(Problem.make(code, capability=capability, detail=detail))
        return TurnAbortView.model_validate(result["data"])

    async def control(
        request: TurnPauseRequest | TurnResumeRequest,
        action: str,
    ) -> TurnPauseView:
        capability = f"turns.{action}"
        name = await resolve_turn_agent(request.agent_id, capability)
        result = await agents.try_dispatch_command(
            command=f"turn_{action}",
            payload={**request.model_dump(), "agent_name": name},
        )
        if result is None:
            raise offline(capability)
        if not result.get("success"):
            detail = str(result.get("error") or "rejected")
            code = (
                ProblemCode.NOT_FOUND
                if detail == "turn_not_found"
                else ProblemCode.FAILED_PRECONDITION
            )
            raise CoreApiError(Problem.make(code, capability=capability, detail=detail))
        return TurnPauseView.model_validate(result["data"])

    async def pause(request: TurnPauseRequest) -> TurnPauseView:
        return await control(request, "pause")

    async def resume(request: TurnResumeRequest) -> TurnPauseView:
        return await control(request, "resume")

    async def rollback(request: TurnRollbackRequest) -> TurnRollbackView:
        data = await call_rollback(request, capability="turns.rollback", dry_run=False)
        return TurnRollbackView.model_validate(data)

    async def rollback_preview(request: TurnRollbackPreviewRequest) -> TurnRollbackPreviewView:
        data = await call_rollback(request, capability="turns.rollback_preview", dry_run=True)
        return TurnRollbackPreviewView.model_validate(data)

    return {
        "turns.abort": abort,
        "turns.detail": detail,
        "turns.nodes_page": nodes_page,
        "turns.get": get,
        "turns.list": list_turns,
        "turns.pause": pause,
        "turns.resume": resume,
        "turns.rollback": rollback,
        "turns.rollback_preview": rollback_preview,
    }


def make_hitl_handlers(store: TurnQueries) -> dict[str, Handler]:
    """将审批查询装入端口处理器表。"""

    async def get(request: HitlGetRequest) -> HitlRequestView:
        view = await store.hitl_request(agent_id=request.agent_id, promise_id=request.promise_id)
        if view is None:
            raise CoreApiError(
                Problem.make(
                    ProblemCode.NOT_FOUND, capability="hitl.get", detail="HITL request not found"
                )
            )
        return view

    async def list_pending(request: HitlListRequest) -> HitlRequestListView:
        return await store.pending_hitl(agent_id=request.agent_id, session_id=request.session_id)

    return {"hitl.get": get, "hitl.list_pending": list_pending}
