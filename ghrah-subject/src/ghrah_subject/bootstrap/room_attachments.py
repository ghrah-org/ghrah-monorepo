"""Observer 附件发布声明，上传子动作没有独立 HTTP 入口。"""

from ..entity.room_attachments import MAX_BYTES
from ..routing.actions import Action

RESERVE = Action.ROOM_ATTACHMENT_RESERVE.value
BEGIN = Action.ROOM_ATTACHMENT_BEGIN.value
APPEND = Action.ROOM_ATTACHMENT_APPEND.value
FINISH = Action.ROOM_ATTACHMENT_FINISH.value
ABORT = Action.ROOM_ATTACHMENT_ABORT.value
READ = Action.ROOM_ATTACHMENT_READ.value
ACTIONS = (RESERVE, BEGIN, APPEND, FINISH, ABORT, READ)


def browser_routes() -> list[dict]:
    """向已授权的 Observer 发布 Room 附件路由。"""
    return [
        {"method": "POST", "path": "/api/project-room/attachment-reserve", "action": RESERVE},
        {"method": "POST", "path": "/api/project-room/attachment-read", "action": READ},
        {
            "method": "POST",
            "path": "/api/project-room/attachment-upload",
            "action": BEGIN,
            "upload": {
                "append": APPEND,
                "finish": FINISH,
                "abort": ABORT,
                "max_bytes": MAX_BYTES,
                "requires_upload_token": True,
            },
        },
    ]
