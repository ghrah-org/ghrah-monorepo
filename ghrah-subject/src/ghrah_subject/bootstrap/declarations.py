"""宿主动作声明与大载荷配置。发布入口和分派校验共用同一份声明。"""

from ghrah_core.project_runtime.manager_contract import (
    ABILITY_UPDATE_MEMBERS,
    BRANCH_CONFIGURE,
)

from .. import agent_messages, appearance, room_attachments, room_chat, storage_settings
from ..ability_choices import ACTION as ABILITY_CHOICES
from ..ability_hosts import PUBLISH as PUBLISH_TOOLS
from ..ability_hosts import SCHEME as HOST_SCHEME
from ..agent_access import ACTION as RESOLVE_AGENT
from ..agent_access import CONTRACT as AGENT_ACCESS_CONTRACT
from ..agent_access import SCHEME as AGENT_ACCESS_SCHEME
from ..project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from ..protocol import ACTIONS, ROOM_COLLECTION, ROOM_ITEM, WORKSPACE_CONFIG
from ..room_chat import ACTIONS as ROOM_CHAT_ACTIONS
from ..room_members import ACTIONS as ROOM_MEMBER_ACTIONS
from ..routing.actions import Action
from ..template_protocol import ACTIONS as TEMPLATE_ACTIONS
from ..template_protocol import CONTRACT as TEMPLATE_CONTRACT

ROOM_DIRECTORY = (*ROOM_COLLECTION, *ROOM_ITEM)
ROOM_ACTIONS = (
    *ROOM_DIRECTORY,
    *ROOM_MEMBER_ACTIONS,
    *ROOM_CHAT_ACTIONS,
    *room_attachments.ACTIONS,
)
ROOM_PAYLOADS = {room_chat.SEND: ["request"], room_chat.RESPOND: ["request"]}

SCHEMES = [
    HOST_SCHEME,
    {
        "name": "project",
        "contract": "ghrah.projects/v1",
        "actions": [
            *ACTIONS,
            ABILITY_CHOICES,
            *TEMPLATE_ACTIONS,
            *WORKSPACE_CONFIG,
            *PROJECT_AGENT_ACTIONS,
            *ROOM_MEMBER_ACTIONS,
            *ROOM_CHAT_ACTIONS,
            *agent_messages.ACTIONS,
            *room_attachments.ACTIONS,
            storage_settings.ACTION,
            *appearance.ACTIONS,
        ],
    },
    {"name": "agent-templates", "contract": TEMPLATE_CONTRACT, "actions": list(TEMPLATE_ACTIONS)},
    {
        "name": AGENT_ACCESS_SCHEME,
        "contract": AGENT_ACCESS_CONTRACT,
        "actions": [RESOLVE_AGENT],
    },
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish", "admit", "withdraw", "check_agent_start", PUBLISH_TOOLS],
    },
]
LARGE_WRITES = (
    "project_agent_create",
    "project_agent_configure",
    BRANCH_CONFIGURE,
    ABILITY_UPDATE_MEMBERS,
)
TEMPLATE_WRITES = ("template_create", "template_update")
TEMPLATE_PAYLOADS = {
    **{name: ["request", "result"] for name in TEMPLATE_WRITES},
    "template_get": ["result"],
    "template_archive": ["result"],
    "template_members": ["result"],
    Action.MEMBER_OPTIONS.value: ["result"],
}
LARGE_PAYLOADS = {name: ["request", "result"] for name in LARGE_WRITES}
