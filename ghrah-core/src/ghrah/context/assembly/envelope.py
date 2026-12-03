"""请求信封只引用历史原文，窗口改写及临时消息按发送时的值保存。"""

import hashlib
import json
from collections.abc import Sequence
from typing import Any

from ghrah.chat.message import ChatMessage


def digest(value: Any) -> str:
    """生成跨进程可验证的内容摘要。"""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def replay_request(
    history: Sequence[ChatMessage], envelope: dict, *, retry: bool = False
) -> list[ChatMessage]:
    """从目标节点的历史视图及其信封恢复实际发送顺序，并校验消息内容。"""
    if retry:
        (overlay,) = envelope["retries"]
        if "assembly_digest" in overlay:
            return replay_request(history, envelope | overlay)
    messages = [
        history[item["index"]] if "index" in item else ChatMessage.from_dict(item["message"])
        for item in envelope["view"]
    ]
    if digest([m.to_dict() for m in messages]) != envelope["assembly_digest"]:
        raise ValueError("Request history does not match envelope")
    if retry:
        # 兼容早期信封记录的重试插入和移除操作。
        for index in reversed(overlay.get("removed_indices", [])):
            del messages[index]
        messages.insert(overlay["index"], ChatMessage.from_dict(overlay["message"]))
    return messages
