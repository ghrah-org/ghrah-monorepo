# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""只读分派器：按动作查表、严格解码、调用门面、校验结果。"""

from __future__ import annotations

import inspect
from collections.abc import Mapping

from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.codec import decode_input
from ghrah_evolution.routing.errors import InvalidActionError, RouteNotRegisteredError
from ghrah_evolution.routing.outcome import ActionOutcome, CallContext
from ghrah_evolution.routing.routes import RouteSpec
from ghrah_evolution.routing.vo_contract import validate_outcome

__all__ = ["Dispatcher"]


class Dispatcher:
    """按冻结的路由表执行动作；Provider 与 HTTP 共用这一条异步分派路径。"""

    def __init__(self, routes: Mapping[Action, RouteSpec]) -> None:
        self._routes = routes

    @property
    def actions(self) -> tuple[str, ...]:
        """已登记的动作名（声明顺序）。"""
        return tuple(row.action.value for row in self._routes.values())

    def route(self, action: str | Action) -> RouteSpec:
        """取一个动作的路由行；未知动作与未登记动作分别失败。"""
        if isinstance(action, Action):
            frozen = action
        else:
            try:
                frozen = Action(action)
            except ValueError:
                raise InvalidActionError(f"未登记的动作: {action}") from None
        try:
            return self._routes[frozen]
        except KeyError:
            raise RouteNotRegisteredError(f"未登记的动作: {action}") from None

    async def dispatch(
        self, action: str | Action, context: CallContext, arguments: object
    ) -> ActionOutcome:
        """执行动作并返回带类型 VO 与真实 effect 的结果。"""
        spec = self.route(action)
        payload = decode_input(spec.input_type, arguments)
        result = spec.handler(context, payload)
        if inspect.isawaitable(result):
            result = await result
        return validate_outcome(spec.action, result)
