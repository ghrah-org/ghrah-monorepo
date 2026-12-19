"""迁入显式分派的动作身份。"""

from collections.abc import Callable
from enum import StrEnum, unique


@unique
class Action(StrEnum):
    PROJECT_AGENT_CREATE = "project_agent_create"
    LIST = "template_list"
    GET = "template_get"
    REVISIONS = "template_revisions"
    MEMBERS = "template_members"
    CREATE = "template_create"
    UPDATE = "template_update"
    ARCHIVE = "template_archive"
    ENDPOINTS = "template_endpoints"
    MEMBER_OPTIONS = "template_member_options"
    ROOM_LIST = "room_list"
    ROOM_GET = "room_get"
    ROOM_CREATE = "room_create"
    ROOM_UPDATE = "room_update"
    ROOM_ARCHIVE = "room_archive"
    ROOM_RESTORE = "room_restore"
    ROOM_MEMBER_LIST = "room_member_list"
    ROOM_MEMBER_ADD = "room_member_add"
    ROOM_MEMBER_REMOVE = "room_member_remove"
    ROOM_MEMBER_SET_DEFAULT_BRANCH = "room_member_set_default_branch"


def implements[F: Callable](action: Action) -> Callable[[F], F]:
    """标记门面所属动作以独立核对显式路由，不注册或发现处理器。"""

    def mark(method: F) -> F:
        setattr(method, "__subject_action__", action)
        return method

    return mark
