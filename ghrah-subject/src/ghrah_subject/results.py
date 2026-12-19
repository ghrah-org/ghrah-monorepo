"""Subject 应用层共用的错误和命令结果。"""

from dataclasses import dataclass

from .entity.common import SubjectError as SubjectError


class StorageError(RuntimeError):
    """存储操作失败，不能据此断定写入是否生效。"""


@dataclass(frozen=True, slots=True)
class Write:
    """应用服务的写入结果与提交事实。"""

    value: dict
    changed: bool
