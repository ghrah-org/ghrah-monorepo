"""迁入显式分派的动作身份。"""

from enum import StrEnum, unique


@unique
class Action(StrEnum):
    LIST = "template_list"
    GET = "template_get"
    REVISIONS = "template_revisions"
    MEMBERS = "template_members"
    CREATE = "template_create"
    UPDATE = "template_update"
    ARCHIVE = "template_archive"
    ENDPOINTS = "template_endpoints"
    MEMBER_OPTIONS = "template_member_options"
