"""消息域在中性层共享的动作名与边界常量。"""

MOUNT = "/scheme/message/default"
SEND = "message_send"
GET = "message_get"
SEND_FROM = "message_send_from"
GET_SENT = "message_get_sent"
COMMIT = "message_commit_managed"
ACTIONS = (SEND, GET, SEND_FROM, GET_SENT, COMMIT)
MAX_TARGETS = 32
