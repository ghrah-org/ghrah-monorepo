# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""配置门面：薄转调配置查询用例。"""

from __future__ import annotations

from ghrah_evolution.entity.inputs import ConfigGetInput
from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.outcome import NO_EFFECT, ActionOutcome, CallContext
from ghrah_evolution.routing.routes import RouteSpec
from ghrah_evolution.service.config_service import ConfigService

__all__ = ["ConfigFacade"]


class ConfigFacade:
    """配置能力的薄门面。"""

    def __init__(self, service: ConfigService) -> None:
        self._service = service

    def routes(self) -> tuple[RouteSpec, ...]:
        """本门面负责的路由行。"""
        return (RouteSpec(Action.CONFIG_GET, ConfigGetInput, self.config_get),)

    async def config_get(self, context: CallContext, arguments: ConfigGetInput) -> ActionOutcome:
        """读取当前运行配置。"""
        del context, arguments
        return ActionOutcome(self._service.query(), NO_EFFECT)
