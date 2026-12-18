"""兼容旧导入路径：消息常量、投影与 Provider 适配器已分层迁移。"""

from ghrah_kernel.provider import ProviderResult

from ghrah_core.bootstrap.message_provider import MessageProvider
from ghrah_core.entity.messages import (
    ACTIONS,
    COMMIT,
    GET,
    GET_SENT,
    MAX_TARGETS,
    MOUNT,
    SEND,
    SEND_FROM,
)
from ghrah_core.service.messages import submission, turn_data
from ghrah_core.service.messages.views import (
    MessageBatchReceipt,
)
from ghrah_core.service.messages.views import (
    delivery_view as _delivery,
)
from ghrah_core.service.messages.views import (
    kind as _kind,
)
from ghrah_core.service.messages.views import (
    receipt_payload as _receipt_payload,
)
from ghrah_core.service.messages.views import (
    sender as _sender,
)

__all__ = [
    "ACTIONS",
    "COMMIT",
    "GET",
    "GET_SENT",
    "MAX_TARGETS",
    "MOUNT",
    "SEND",
    "SEND_FROM",
    "MessageProvider",
    "_delivery",
    "_kind",
    "_sender",
    "receipt_result",
    "submission",
    "turn_data",
]


def receipt_result(receipt: MessageBatchReceipt) -> ProviderResult:
    """返回旧 Provider 信封；新调用方直接使用消息应用服务的中性结果。"""
    payload = _receipt_payload(receipt)
    return ProviderResult(payload, "EFFECT_OCCURRED" if payload["created"] else "NO_EFFECT")
