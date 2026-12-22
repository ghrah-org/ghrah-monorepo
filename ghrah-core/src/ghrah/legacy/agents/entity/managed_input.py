"""为受管工具准备持久问答或经审批的效果。"""

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

type HumanInputPort = Callable[[str], Coroutine[Any, Any, bool]]


@dataclass(frozen=True, slots=True)
class InputRequest:
    """待持久登记的用户输入及其请求内容。"""

    kind: str
    prompt: dict
