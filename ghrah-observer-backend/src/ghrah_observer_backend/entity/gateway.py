# SPDX-License-Identifier: Apache-2.0
"""网关交付给 HTTP 编码器的结果与失败证据。"""

from dataclasses import dataclass
from typing import Literal

UploadStage = Literal["begin", "append", "finish"]


@dataclass(frozen=True, slots=True)
class CallOutcome:
    """已交付的值和效果证据。值由本次调用独占，不向其他调用共享。"""

    value: object
    effect: str


class ForwardError(Exception):
    """转发失败。未取得远端结算时不能推断业务没有写入。"""

    def __init__(
        self,
        code: str,
        effect: str = "UNKNOWN",
        message: str | None = None,
        *,
        stage: UploadStage | None = None,
    ) -> None:
        super().__init__(code)
        self.code, self.effect, self.message = code, effect, message
        self.stage = stage


@dataclass(frozen=True, slots=True)
class UploadRoute:
    """流式文件路由的写入、提交、取消动作及字节上限。"""

    append: str
    finish: str
    abort: str
    max_bytes: int
    requires_upload_token: bool = False
