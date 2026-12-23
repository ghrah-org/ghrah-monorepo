"""Room 聊天动作与同源浏览器入口声明。"""

from ghrah_kernel.wire import MAX_MESSAGE_BYTES

from ..routing.actions import Action

SEND = Action.ROOM_CHAT_SEND.value
READ = Action.ROOM_CHAT_READ.value
RESPOND = Action.ROOM_HUMAN_INPUT_RESPOND.value
SET_DEFAULT = Action.ROOM_MEMBER_SET_DEFAULT_BRANCH.value
ARCHIVE = Action.ROOM_CHAT_ARCHIVE_HISTORY.value
ACTIONS = (SEND, READ, SET_DEFAULT, ARCHIVE, RESPOND)


def browser_routes(
    *, set_default: bool = False, archive: bool = False, human_input: bool = False
) -> list[dict[str, str | int]]:
    """保留正式聊天的同源 HTTP 路径。"""
    routes = [
        {"method": "POST", "path": "/api/project-room/transcript", "action": READ},
        {
            "method": "POST",
            "path": "/api/project-room/messages",
            "action": SEND,
            "request_body_bytes": 6 * MAX_MESSAGE_BYTES,
        },
    ]
    if set_default:
        routes.append(
            {"method": "POST", "path": "/api/project-room/default-branch", "action": SET_DEFAULT}
        )
    if archive:
        routes.append(
            {"method": "POST", "path": "/api/project-room/transcript/archive", "action": ARCHIVE}
        )
    if human_input:
        routes.append(
            {
                "method": "POST",
                "path": "/api/project-room/respond",
                "action": RESPOND,
                "request_body_bytes": "rpc",
            }
        )
    return routes
