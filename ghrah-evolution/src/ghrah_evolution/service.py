"""自进化应用服务：校验命令、事务内 CAS 与幂等、返回稳定线格式。

动作名为 Provider action 的最后一段：
run_submit/run_get/run_list/run_cancel/policy_list/candidate_get/candidate_reassess/
candidate_approve/candidate_reject/candidate_publish。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .contracts import (
    cancel_request,
    candidate_get_request,
    list_request,
    run_id_request,
    submit_request,
)
from .domain.models import EvolutionError
from .domain.policies import policy_list
from .ports import Clock, IdStore, SystemClock, Uuid7Store
from .review_service import ReviewActionsMixin
from .store.store import EvolutionStore
from .store.views import build_candidate_view, build_run_view


class EvolutionService(ReviewActionsMixin):
    """自进化同步命令处理器；不等待外部服务、不执行 Skill 文本。"""

    def __init__(
        self,
        store: EvolutionStore,
        *,
        ids: IdStore | None = None,
        clock: Clock | None = None,
    ):
        self.store = store
        self.ids: IdStore = ids or Uuid7Store()
        self.clock: Clock = clock or SystemClock()

    def _now(self) -> datetime:
        return self.clock.now()

    def dispatch(
        self, action: str, payload: object, *, principal: str = "unknown"
    ) -> dict[str, Any]:
        """分发一个已认证的 Provider 动作，失败抛出 EvolutionError。"""
        handler = getattr(self, f"_action_{action}", None)
        if handler is None:
            raise EvolutionError("ACTION_NOT_FOUND", f"未知动作: {action}")
        return handler(payload, principal)

    def _action_run_submit(self, payload: object, principal: str) -> dict[str, Any]:
        del principal
        request = submit_request(payload)
        run_id = self.ids.new_id()
        view = self.store.submit_run(run_id=run_id, **request)
        created = view["id"] == run_id
        wire = build_run_view(self.store, view["id"])
        return {
            "run_id": view["id"],
            "status": view["status"],
            "created": created,
            "run": wire,
        }

    def _action_run_get(self, payload: object, principal: str) -> dict[str, Any]:
        del principal
        request = run_id_request(payload)
        return build_run_view(self.store, request["run_id"])

    def _action_run_list(self, payload: object, principal: str) -> dict[str, Any]:
        del principal
        request = list_request(payload)
        page = self.store.list_runs(**request)
        items = [{**item, "run_id": item["id"]} for item in page["items"]]
        return {"items": items, "next_cursor": page["next_cursor"]}

    def _action_run_cancel(self, payload: object, principal: str) -> dict[str, Any]:
        del principal
        request = cancel_request(payload)
        self.store.cancel_run(**request)
        return build_run_view(self.store, request["run_id"])

    def _action_policy_list(self, payload: object, principal: str) -> dict[str, Any]:
        del principal
        if not isinstance(payload, dict) or payload:
            raise EvolutionError("INVALID_ARGUMENT", "policy_list 不接受任何字段")
        return {"items": policy_list()}

    def _action_candidate_get(self, payload: object, principal: str) -> dict[str, Any]:
        del principal
        request = candidate_get_request(payload)
        return build_candidate_view(self.store, request["candidate_id"])
