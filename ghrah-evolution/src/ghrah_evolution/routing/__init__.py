# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 路由层：动作身份、显式路由表、严格编解码与只读分派。"""

from ghrah_evolution.routing.actions import Action
from ghrah_evolution.routing.codec import decode_input, encode_outcome, encode_vo
from ghrah_evolution.routing.dispatch import Dispatcher
from ghrah_evolution.routing.errors import (
    EvolutionContractError,
    InvalidActionError,
    InvalidArgumentsError,
    RouteNotRegisteredError,
)
from ghrah_evolution.routing.outcome import (
    EFFECT_OCCURRED,
    NO_EFFECT,
    ActionOutcome,
    CallContext,
    Effect,
)
from ghrah_evolution.routing.routes import Handler, RouteSpec, build_routes
from ghrah_evolution.routing.schemes import SCHEMES, validate_contract
from ghrah_evolution.routing.vo_contract import VO_TYPES

__all__ = [
    "EFFECT_OCCURRED",
    "NO_EFFECT",
    "SCHEMES",
    "VO_TYPES",
    "Action",
    "ActionOutcome",
    "CallContext",
    "Dispatcher",
    "Effect",
    "EvolutionContractError",
    "Handler",
    "InvalidActionError",
    "InvalidArgumentsError",
    "RouteNotRegisteredError",
    "RouteSpec",
    "build_routes",
    "decode_input",
    "encode_outcome",
    "encode_vo",
    "validate_contract",
]
