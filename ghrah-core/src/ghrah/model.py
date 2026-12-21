"""兼容旧导入路径：模型适配器已迁至 ``adapters.model``。"""

from ghrah.adapters.model import (
    ChatExecution,
    ChatModel,
)

__all__ = ["ChatExecution", "ChatModel"]
