"""校验 Project Room 聊天的归属并转发到 Core。"""

import sqlite3

from ghrah.agents.ask import ASK_KIND
from ghrah_core.message_management import MOUNT as CORE
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

from .agent_store import AgentStore
from .message_port import call_message_port
from .projects import Projects
from .room_attachments import RoomAttachments
from .room_members import RoomMembers
from .rooms import Rooms
from .storage import SubjectError, Write
from .validation import resource_id

SEND = "room_chat_send"
READ = "room_chat_read"
RESPOND = "room_human_input_respond"
SET_DEFAULT = "room_member_set_default_branch"
ARCHIVE = "room_chat_archive_history"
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
        human_input_enabled: bool = False,
    ) -> None:
        self._caller = caller
        self._projects = projects
        self._rooms = rooms
        self._members = members
        self._agents = agents
        self._attachments = attachments
        self._attachments_enabled = attachments_enabled
        self._human_input_enabled = human_input_enabled

    async def send(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        client_request_id: str,
        branch_id: str | None = None,
        text: str = "",
        blocks: list | None = None,
        purpose: str = "task",
        target_turn_id: str | None = None,
    ) -> ProviderResult:
        """只允许当前有效的 Room 成员接收新消息，保留历史请求的回执。"""
        project = self._projects.get(project_id=project_id)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        default_branch, active = self._members.chat_target(project_id, room_id, agent_id)
        selected = resource_id(branch_id) if branch_id is not None else default_branch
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
        allow_new = active and not (project["archived"] or room["archived"])
        selected, reserved = self._rooms.prepare_turn(
            client_request_id,
            room_id,
            agent_id,
            selected,
            explicit=branch_id is not None,
            allow_new=allow_new,
        )
        try:
            result = await call_message_port(
                self._caller,
                context,
                CORE,
                "room_message_append",
                {
                    "project_id": project_id,
                    "room_id": room_id,
                    "agent_id": agent_id,
                    "branch_id": selected,
                    "client_request_id": client_request_id,
                    "text": text,
                    "purpose": purpose,
                    "target_turn_id": target_turn_id,
                    **({"blocks": blocks} if blocks is not None else {}),
                    "allow_new": allow_new,
                },
            )
        except ProviderFault as exc:
            if reserved and exc.effect == "NO_EFFECT":
                self._rooms.discard_turn(client_request_id)
            if exc.code == "TARGET_READ_ONLY":
                raise SubjectError("ROOM_READ_ONLY", "该成员当前无法接收新消息") from exc
            raise

        deliveries = result.value.get("deliveries") if isinstance(result.value, dict) else None
        if (
            not isinstance(deliveries, list)
            or len(deliveries) != 1
            or not isinstance(deliveries[0], dict)
        ):
            raise ProviderFault("CORE_UNAVAILABLE", "无法核对 Room 投递回执，请用原请求重试")
        try:
            self._rooms.record_turn(
                client_request_id, result.value.get("message_id"), deliveries[0]
            )
        except SubjectError as exc:
            raise ProviderFault(
                "CORE_UNAVAILABLE", "无法核对 Room 投递回执，请用原请求重试"
            ) from exc
        except sqlite3.Error as exc:
            raise ProviderFault(
                "STORAGE_UNAVAILABLE", "Room 投递已受理，回执保存失败，请用原请求重试"
            ) from exc
        return result

    async def set_default_branch(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        branch_id: str,
        expected_revision: int,
    ) -> Write:
        """验证分支归属后更新成员的默认投递入口。"""
        branch_id = resource_id(branch_id)
        self._rooms.get(project_id=project_id, room_id=room_id)
        _, active = self._members.chat_target(project_id, room_id, agent_id)
        if not active:
            raise SubjectError("ROOM_READ_ONLY", "该成员当前无法接收 Room 消息")
        branch = await call_message_port(
            self._caller,
            context,
            CORE,
            "room_branch_check",
            {"agent_id": agent_id, "branch_id": branch_id},
        )
        target = branch.value
        if target.get("branch_id") != branch_id or not isinstance(target.get("head_node_id"), str):
            raise SubjectError("BRANCH_NOT_FOUND", "无法核对 Core 返回的默认分支链头")
        return self._members.set_default_branch(
            project_id, room_id, agent_id, branch_id, expected_revision
        )

    async def read(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        room_id: str,
        before: str | None = None,
        summary: bool = False,
        detail: dict | None = None,
    ) -> ProviderResult:
        """补充 Room 标题、写入状态和历史收件人名称。"""
        project = self._projects.get(project_id=project_id)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        response = await call_message_port(
            self._caller,
            context,
            CORE,
            "room_transcript_read",
            {
                "project_id": project_id,
                "room_id": room_id,
                "before": before,
                **({"summary": summary} if summary is not False else {}),
                **({"detail": detail} if detail is not None else {}),
            },
        )
        if detail is not None:
            return response
        data = response.value
        for turn in data["turns"]:
            self._rooms.turn_room(turn["agent_id"], turn, room_id=room_id)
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
                "human_input_enabled": self._human_input_enabled,
                **data,
                "turns": [
                    {**turn, "agent_name": names[turn["agent_id"]]} for turn in data["turns"]
                ],
            },
            "NO_EFFECT",
        )

    async def archive(
        self, context: ProviderContext, /, *, project_id: str, room_id: str
    ) -> ProviderResult:
        """校验 Room 可写，再归档较早的聊天记录。"""
        project = self._projects.get(project_id=project_id)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        if project["archived"] or room["archived"]:
            raise SubjectError("ROOM_READ_ONLY", "此 Room 只读")
        return await call_message_port(
            self._caller,
            context,
            CORE,
            "room_history_archive",
            {"project_id": project_id, "room_id": room_id},
        )

    async def respond(
        self,
        context: ProviderContext,
        /,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        request_id: str,
        answers: list | dict | None,
        kind: str = ASK_KIND,
    ) -> ProviderResult:
        """核对项目、Room 与有效成员后，向 Core 提交原请求的答复。"""
        if not self._human_input_enabled:
            raise SubjectError("ACCESS_DENIED", "此发行版未开放人类输入答复")
        project = self._projects.get(project_id=project_id)
        room = self._rooms.get(project_id=project_id, room_id=room_id)
        _, active = self._members.chat_target(project_id, room_id, agent_id)
        if not active or project["archived"] or room["archived"]:
            raise SubjectError("ROOM_READ_ONLY", "原 Room 或成员已停用")
        return await call_message_port(
            self._caller,
            context,
            CORE,
            "room_input_respond",
            {
                "project_id": project_id,
                "room_id": room_id,
                "agent_id": agent_id,
                "request_id": request_id,
                "answers": answers,
                "kind": kind,
            },
        )
