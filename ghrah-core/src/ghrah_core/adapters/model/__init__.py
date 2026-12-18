"""模型端点与受管执行运行时的适配器。"""

from .chat_completions import ChatExecution, ChatModel

__all__ = ["ChatExecution", "ChatModel"]
