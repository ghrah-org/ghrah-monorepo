"""消息域应用服务。"""

from .service import MessageService
from .views import receipt_payload, submission, turn_data

__all__ = ["MessageService", "receipt_payload", "submission", "turn_data"]
