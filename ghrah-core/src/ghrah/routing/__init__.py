"""路由层：动作身份、DTO、显式路由、分发与薄门面。"""

from ghrah.routing.actions import Action
from ghrah.routing.dispatch import Dispatcher
from ghrah.routing.errors import (
    InvalidActionError,
    InvalidArgumentsError,
    RouteNotRegisteredError,
    RoutingError,
)
from ghrah.routing.routes import (
    RouteSpec,
    build_routes,
)

__all__ = [
    "Action",
    "Dispatcher",
    "InvalidActionError",
    "InvalidArgumentsError",
    "RouteNotRegisteredError",
    "RouteSpec",
    "RoutingError",
    "build_routes",
]
