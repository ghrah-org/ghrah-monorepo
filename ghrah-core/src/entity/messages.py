"""消息域在中性层共享的动作名与边界常量。"""

MOUNT = "/scheme/message/default"
SEND = "message_send"
GET = "message_get"
SEND_FROM = "message_send_from"
GET_SENT = "message_get_sent"
COMMIT = "message_commit_managed"
ACTIONS = (SEND, GET, SEND_FROM, GET_SENT, COMMIT)
MAX_TARGETS = 32

ROOM_APPEND = "room_message_append"
ROOM_READ = "room_transcript_read"
ROOM_RESPOND = "room_input_respond"
ROOM_CHECK = "room_branch_check"
ROOM_ARCHIVE = "room_history_archive"
ROOM_ACTIONS = (ROOM_APPEND, ROOM_READ, ROOM_CHECK, ROOM_ARCHIVE, ROOM_RESPOND)
ROOM_INPUT_ASK = "ask"
ROOM_INPUT_WORKSPACE_WRITE = "workspace_write"
ROOM_INPUT_WORKSPACE_SHELL = "workspace_shell"
ROOM_INPUT_KINDS = frozenset(
    {
        ROOM_INPUT_ASK,
        ROOM_INPUT_WORKSPACE_WRITE,
        ROOM_INPUT_WORKSPACE_SHELL,
    }
)
