"""只压缩受管轮次已完成的纯文本历史。"""

from dataclasses import dataclass

from ghrah_core.legacy.agents.entity.turn_state import ModelInput
from ghrah_core.legacy.chat.actor import Message

_KEEP_RECENT = 4


_BATCH_SIZE = 8


@dataclass(frozen=True, slots=True)
class HistoryPrefix:
    """标出初始已完成历史与本轮活跃输入的边界。"""

    start: int
    end: int

    def summarizable(self, inputs: list[ModelInput]) -> HistoryPrefix | None:
        """保留最近完整对话，遇到附件就结束可压缩前缀。"""
        start = self.start
        if (self.end - start) % 2:
            # 分支摘要作为独立的 user 消息进入模型输入。
            start += 1
        limit = min(self.end - _KEEP_RECENT * 2, start + _BATCH_SIZE * 2)
        end = start
        for offset in range(start, limit, 2):
            user, assistant = inputs[offset : offset + 2]
            if (
                not isinstance(user, Message)
                or user.role != "user"
                or not isinstance(assistant, Message)
                or assistant.role != "assistant"
                or any(block.type != "text" for item in (user, assistant) for block in item.blocks)
            ):
                break
            end += 2
        return HistoryPrefix(start, end) if end > start else None
