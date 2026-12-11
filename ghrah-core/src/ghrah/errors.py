"""可由 Core 调用入口投影成协议错误的领域失败。"""


class CoreError(ValueError):
    """在应用边界携带稳定错误码。"""

    def __init__(self, code: str, message: str, *, effect_unknown: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.effect_unknown = effect_unknown
