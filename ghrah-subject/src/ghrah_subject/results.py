"""Subject 应用层共用的错误和命令结果。"""

from dataclasses import dataclass


class StorageError(RuntimeError):
    """存储操作失败，不能据此断定写入是否生效。"""


class SubjectError(ValueError):
    """可投影到 Scheme 和 Web 接口的领域错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Write:
    """应用服务的写入结果与提交事实。"""

    value: dict
    changed: bool
