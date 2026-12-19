"""与宿主及存储无关的调用身份和业务错误。"""

from dataclasses import dataclass


class SubjectError(ValueError):
    """可投影到 Scheme 和 Web 接口的领域错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CallContext:
    """由受信入口提供，请求体不能指定。"""

    principal: str
    resource: str
    invocation_id: str | None
    deadline: float | None


class StorageError(RuntimeError):
    """存储操作失败，不能据此断定写入是否生效。"""
