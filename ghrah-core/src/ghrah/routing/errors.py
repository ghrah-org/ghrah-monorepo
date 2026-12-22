"""路由层的类型化错误，宿主可据错误码稳定转换。"""

from ghrah.legacy.errors import CoreError
from ghrah.routing.actions import Action


class RoutingError(CoreError):
    """路由解析、查表、参数解码或结果封装失败。"""


class InvalidActionError(RoutingError):
    """动作名不在全局 Action 身份清单中。"""

    def __init__(self, action: object) -> None:
        """记录无法识别的动作名。"""
        super().__init__("NOT_SUPPORTED", f"不支持的 Core 动作: {action}")


class RouteNotRegisteredError(RoutingError):
    """动作合法但没有显式注册的路由行。"""

    def __init__(self, action: Action) -> None:
        """记录缺少路由的合法动作。"""
        super().__init__("NOT_SUPPORTED", f"不支持的 Core 动作: {action.value}（未注册路由）")


class InvalidArgumentsError(RoutingError):
    """协议传入的参数不是本路由接受的形状。"""

    def __init__(self, message: str = "Core 动作参数必须为映射") -> None:
        """使用稳定的无效参数错误码。"""
        super().__init__("INVALID_ARGUMENT", message)
