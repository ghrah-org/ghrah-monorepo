"""模型输出和内部轮次结束信号。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class EndTask:
    """受信模型适配器报告的自动结束，沿用 Core 的回复优先级。"""

    visible_text: str = ""
    summary: str = ""
    accumulated_reply: str = ""

    def reply(self) -> str:
        """依次选择当前文本、摘要和累积回复。"""
        for value in (self.visible_text, self.summary, self.accumulated_reply):
            if value.strip():
                return value
        return "Task completed"
