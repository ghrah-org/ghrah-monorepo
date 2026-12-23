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


@dataclass(frozen=True, slots=True)
class CommandResult:
    """本地命令的业务值与变更证据，具体动作以独立子类声明公开值类型。"""

    value: object
    changed: bool


@dataclass(frozen=True, slots=True)
class QueryResult:
    """为有多种公开返回形状的查询保留一个独立输出类型。"""

    value: object


class StorageError(RuntimeError):
    """存储操作失败，不能据此断定写入是否生效。"""
