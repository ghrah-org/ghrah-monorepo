"""校验 Project Room 聊天的归属并转发到 Core。"""

from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .agent_store import AgentStore
from .projects import Projects
from .room_attachments import RoomAttachments
from .room_members import RoomMembers
from .rooms import Rooms
from .storage import SubjectError

SEND = "room_chat_send"
READ = "room_chat_read"
ACTIONS = (SEND, READ)
CORE = "/scheme/message/project-room"
EFFECTS = {
    "PROVIDER_REPORTED_NO_EFFECT": "NO_EFFECT",
    "PROVIDER_REPORTED_EFFECT": "EFFECT_OCCURRED",
    "NOT_DISPATCHED": "NO_EFFECT",
}


def browser_routes() -> list[dict[str, str]]:
    """保留正式聊天的同源 HTTP 路径。"""
    return [
        {"method": "POST", "path": "/api/project-room/transcript", "action": READ},
        {"method": "POST", "path": "/api/project-room/messages", "action": SEND},
    ]


class RoomChat:
    """Subject 的房间与成员关系限定 Core 内读写的会话。"""

    def __init__(
        self,
        caller: KernelClient,
        projects: Projects,
        rooms: Rooms,
        members: RoomMembers,
        agents: AgentStore,
        attachments: RoomAttachments,
        *,
        attachments_enabled: bool,
    ) -> None:
        self._caller = caller
        self._projects = projects
        self._rooms = rooms
        self._members = members
        self._agents = agents
        self._attachments = attachments
        self._attachments_enabled = attachments_enabled

    async def _call(self, context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
        try:
            handle = await self._caller.open(CORE, actions=[action])
            try:
                invocation = await self._caller.invoke(
                    handle, action, arguments, deadline=context.deadline
                )
                try:
                    result = await self._caller.wait(invocation)
                finally:
                    await self._caller.close(invocation)
            finally:
                await self._caller.close(handle)
        except (RemoteError, OSError) as exc:
            raise ProviderFault("CORE_UNAVAILABLE", "Core 聊天请求结果待确认") from exc
        effect = EFFECTS.get(result.effect_evidence, "UNKNOWN")
        if result.delivery_status != "DELIVERED":
            raise ProviderFault("CORE_UNAVAILABLE", "Core 聊天请求结果待确认", effect=effect)
        if result.error is not None:
            raise ProviderFault(result.error.code, result.error.message, effect=effect)
        return ProviderResult(result.value, effect)

    async def send(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        client_request_id: str,
        text: str = "",
        blocks: list | None = None,
    ) -> ProviderResult:
        """只允许当前有效的 Room 成员接收新消息，保留历史请求的回执。"""
        project = self._projects.get(project_id=project_id)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        session_id, active = self._members.chat_target(project_id, room_id, agent_id)
        if blocks is not None:
            if not isinstance(blocks, list) or not 1 <= len(blocks) <= 8 or text:
                raise SubjectError("INVALID_ARGUMENT", "请提交文本或内容块")
            for block in blocks:
                if not isinstance(block, dict):
                    raise SubjectError("INVALID_ARGUMENT", "消息内容块无效")
                if block.get("type") in ("image", "file"):
                    attachment = self._attachments.describe(
                        project_id, room_id, block.get("attachment_id")
                    )
                    kind = "image" if attachment["mime"].startswith("image/") else "file"
                    if block["type"] != kind:
                        raise SubjectError("INVALID_ARGUMENT", "附件类型不符")
        return await self._call(
            context,
            "room_message_append",
            {
                "project_id": project_id,
                "room_id": room_id,
                "agent_id": agent_id,
                "session_id": session_id,
                "client_request_id": client_request_id,
                "text": text,
                **({"blocks": blocks} if blocks is not None else {}),
                "allow_new": active and not (project["archived"] or room["archived"]),
            },
        )

    async def read(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        room_id: str,
        before: str | None = None,
    ) -> ProviderResult:
        """补充 Room 标题、写入状态和历史收件人名称。"""
        project = self._projects.get(project_id=project_id)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        response = await self._call(
            context,
            "room_transcript_read",
            {"project_id": project_id, "room_id": room_id, "before": before},
        )
        data = response.value
        names = {
            agent_id: self._agents.get(project_id=project_id, agent_id=agent_id)["name"]
            for agent_id in {turn["agent_id"] for turn in data["turns"]}
        }
        return ProviderResult(
            {
                "project_id": project_id,
                "room_id": room_id,
                "title": room["name"],
                "read_only": project["archived"] or room["archived"],
                "attachments_enabled": self._attachments_enabled,
                **data,
                "turns": [
                    {**turn, "agent_name": names[turn["agent_id"]]} for turn in data["turns"]
                ],
            },
            "NO_EFFECT",
        )
