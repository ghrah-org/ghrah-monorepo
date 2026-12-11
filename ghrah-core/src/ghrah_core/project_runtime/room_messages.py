"""Core 的受信 Room 文本受理与轮次读取端口。"""

from inspect import signature

from ghrah.agents.ask import ASK_KIND, ask_answers
from ghrah.agents.tool_approval import approval_answer
from ghrah.chat.content import block_text, content_blocks
from ghrah.communication.queries import RoomToolStatus
from ghrah.communication.records import MessageBatchReceipt, RoomAddress, RoomTarget, TurnRecord
from ghrah.communication.submission import Submission
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah.validation import identifier
from ghrah_kernel.payloads import encode_payload
from ghrah_kernel.provider import ProviderResult

from .workspace_publication import WORKSPACE_SHELL_KIND, WORKSPACE_WRITE_KIND

SCHEME = "project-room-messages"
CONTRACT = "ghrah.project-room-messages/v1"
APPEND = "room_message_append"
READ = "room_transcript_read"
RESPOND = "room_input_respond"
CHECK = "room_branch_check"
ARCHIVE = "room_history_archive"
ACTIONS = (APPEND, READ, CHECK, ARCHIVE, RESPOND)
INPUT_KINDS = frozenset({ASK_KIND, WORKSPACE_WRITE_KIND, WORKSPACE_SHELL_KIND})
PAGE_SIZE = 20
PAGE_BYTES = 36_000
SENDER = "project-room-viewer"


def turn_control_wire(turn: TurnRecord) -> dict:
    """按原投递投影可用于后续控制的目标、代次和状态。"""
    delivery = turn.delivery
    return {
        "turn_id": turn.turn_id,
        "delivery_id": delivery.delivery_id,
        "agent_id": delivery.agent_id,
        "session_id": delivery.session_id,
        "branch_id": delivery.branch_id,
        "instance_id": delivery.instance_id,
        "generation": delivery.execution_generation,
        "state": delivery.control_state,
        "pause_mode": delivery.pause_mode,
        "error": delivery.error,
    }


def turn_wire(turn: TurnRecord, *, legacy: bool = True) -> dict:
    """投影持久轮次、实际收件分支和关联回复。"""
    delivery, message = turn.delivery, turn.message
    reply = turn.reply
    control = turn_control_wire(turn)
    if not legacy:
        del control["session_id"]
    return {
        **control,
        "sequence": str(delivery.sequence),
        "message_id": message.message_id,
        "sender_branch_id": message.sender_branch_id,
        "sender_turn_id": message.sender_turn_id,
        "client_request_id": message.client_request_id,
        "text": message.text,
        "blocks": [block.wire() for block in message.blocks],
        "submitted_at": delivery.submitted_at,
        "started_at": delivery.started_at,
        "finished_at": delivery.finished_at,
        "reply": {"message_id": reply.message_id, "text": reply.text} if reply else None,
    }


def receipt_result(
    receipt: MessageBatchReceipt, client_request_id: str, *, legacy: bool = True
) -> ProviderResult:
    """将持久受理结果投影为 Room 或 Agent 的投递回执。"""
    return ProviderResult(
        {
            "created": receipt.created,
            "message_id": receipt.turns[0].message.message_id,
            "client_request_id": client_request_id,
            "deliveries": [
                {
                    "delivery_id": turn.delivery.delivery_id,
                    "agent_id": turn.delivery.agent_id,
                    **({"session_id": turn.delivery.session_id} if legacy else {}),
                    "branch_id": turn.delivery.branch_id,
                    "turn_id": turn.turn_id,
                    "state": turn.delivery.control_state,
                }
                for turn in receipt.turns
            ],
        },
        "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT",
    )


def history_before(before: str | None) -> int | None:
    """把线上的十进制游标转换为持久轮次顺序。"""
    if before is None:
        return None
    if (
        not isinstance(before, str)
        or not before.isascii()
        or not before.isdecimal()
        or not 1 <= len(before) <= 19
    ):
        raise CoreError("INVALID_ARGUMENT", "轮次历史游标无效")
    return int(before)


def turn_page(
    rows: tuple[TurnRecord, ...],
    *,
    tools: dict[str, list[RoomToolStatus]] | None = None,
    inputs: dict[str, dict] | None = None,
    legacy: bool = True,
) -> ProviderResult:
    """返回按时间正序的一页轮次，并限制返回体积。"""
    page = []
    remaining = PAGE_BYTES
    for row in rows:
        item = turn_wire(row, legacy=legacy)
        statuses = tools.get(row.turn_id) if tools else None
        if statuses:
            item["tool_calls"] = statuses
        if inputs and row.turn_id in inputs:
            item["human_input"] = inputs[row.turn_id]
        size = len(encode_payload(item))
        if len(page) == PAGE_SIZE or size > remaining:
            break
        page.append(item)
        remaining -= size
    if rows and not page:
        raise CoreError("RECORD_TOO_LARGE", "单条轮次超过读面预算")
    return ProviderResult(
        {
            "turns": page[::-1],
            "next_before": page[-1]["sequence"] if len(rows) > len(page) else None,
        },
        "NO_EFFECT",
    )


class RoomMessages:
    """将已授权的 Room 操作交给 Core Message 权威。"""

    def __init__(self, core: Core) -> None:
        self._messages, self._agents = core.messages, core.agents
        self._chains = core.action_chains

    def invoke(self, action: str, arguments: dict) -> ProviderResult:
        """校验项目聊天请求形状并分发。"""
        handler = {
            APPEND: self.append,
            READ: self.read,
            CHECK: self.check_branch,
            ARCHIVE: self.archive,
            RESPOND: self.respond,
        }[action]
        try:
            signature(handler).bind(**arguments)
        except TypeError as exc:
            raise CoreError("INVALID_ARGUMENT", "Room 消息请求参数无效") from exc
        return handler(**arguments)

    def append(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        client_request_id: str,
        session_id: str | None = None,
        allow_new: bool,
        branch_id: str,
        explicit: bool = False,
        text: str = "",
        blocks: list | None = None,
    ) -> ProviderResult:
        """受理已核定的单收件人文本，或回放已提交的回执。"""
        if type(allow_new) is not bool or type(explicit) is not bool:
            raise CoreError("INVALID_ARGUMENT", "Room 受理模式无效")
        identifier(branch_id, "Room 投递分支标识")
        payload = content_blocks(blocks) if blocks is not None else ()
        if blocks is not None and (not payload or text):
            raise CoreError("INVALID_ARGUMENT", "请提交文本或内容块")
        legacy = session_id is not None
        session_id = self._room_storage_scope(project_id, room_id, agent_id, session_id)
        receipt = self._messages.accept_external_many(
            SENDER,
            (RoomTarget(agent_id, session_id, branch_id, explicit),),
            Submission(client_request_id, block_text(payload) if payload else text, payload),
            room=RoomAddress(project_id, room_id),
            allow_new=allow_new,
        )
        return receipt_result(receipt, client_request_id, legacy=legacy)

    def _room_storage_scope(
        self, project_id: str, room_id: str, agent_id: str, session_id: str | None
    ) -> str:
        if session_id is not None:
            self._session(project_id, room_id, agent_id, session_id)
            return session_id
        try:
            return self._agents.room_session(project_id, agent_id, room_id).session_id
        except CoreError as exc:
            if exc.code != "SESSION_NOT_FOUND":
                raise
            raise CoreError("BRANCH_NOT_FOUND", "Room 成员没有已创建的分支") from exc

    def _session(self, project_id: str, room_id: str, agent_id: str, session_id: str) -> None:
        if self._agents.session(agent_id, session_id).room_scope != (project_id, room_id):
            raise CoreError("SESSION_NOT_FOUND", "会话不属于指定 Room 成员")

    def check_branch(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        branch_id: str,
        session_id: str | None = None,
    ) -> ProviderResult:
        """确认目标分支可写，并向 Branch 调用者返回当前链头。"""
        legacy = session_id is not None
        session_id = self._room_storage_scope(project_id, room_id, agent_id, session_id)
        target = self._messages.branch_target(agent_id, session_id, branch_id)
        branch = self._chains.require_writable(session_id, target.branch_id)
        value = {"branch_id": branch.branch_id}
        if not legacy:
            value["head_node_id"] = branch.head_node_id
        return ProviderResult(value, "NO_EFFECT")

    def read(self, *, project_id: str, room_id: str, before: str | None = None) -> ProviderResult:
        """按持久顺序读最近一页或更早一页，限制返回体积。"""
        room = RoomAddress(project_id, room_id)
        cursor = history_before(before)
        through = self._messages.room_archive_through(room)
        after = through if cursor is None or cursor > through + 1 else 0
        rows = self._messages.room_turns(room, before=cursor, after=after, limit=PAGE_SIZE + 1)
        turn_ids = tuple(row.turn_id for row in rows)
        tools = self._messages.room_tool_statuses(room, turn_ids)
        asks = self._messages.human_inputs.pending(room, turn_ids, kind=ASK_KIND)
        inputs = {
            turn_id: {
                "request_id": request["request_id"],
                "expires_at": request["expires_at"],
                "questions": request["prompt"]["questions"],
            }
            for turn_id, request in asks.items()
        }
        for kind, fields in (
            (WORKSPACE_WRITE_KIND, ("file_path", "bytes", "overwrite", "preview", "truncated")),
            (WORKSPACE_SHELL_KIND, ("command", "cwd", "read_roots", "write_roots", "timeout_ms")),
        ):
            approvals = self._messages.human_inputs.pending(room, turn_ids, kind=kind)
            inputs.update(
                {
                    turn_id: {
                        "kind": kind,
                        "request_id": request["request_id"],
                        "expires_at": request["expires_at"],
                        **{key: request["prompt"][key] for key in fields},
                    }
                    for turn_id, request in approvals.items()
                }
            )
        page = turn_page(rows, tools=tools, inputs=inputs).value
        return ProviderResult(
            {
                **page,
                "next_before": page["next_before"] or (str(after + 1) if after else None),
                "archive_through": str(through),
            },
            "NO_EFFECT",
        )

    def archive(self, *, project_id: str, room_id: str) -> ProviderResult:
        """手动归档已完成的旧轮次。"""
        changed = self._messages.archive_room_history(RoomAddress(project_id, room_id))
        return ProviderResult({"changed": changed}, "EFFECT_OCCURRED" if changed else "NO_EFFECT")

    def respond(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        request_id: str,
        answers: list | dict | None,
        session_id: str | None = None,
        kind: str = ASK_KIND,
    ) -> ProviderResult:
        """提交答复并按原分支队首预约继续。"""
        if kind not in INPUT_KINDS:
            raise CoreError("INVALID_ARGUMENT", "人类输入请求种类无效")
        if kind != ASK_KIND and answers is None:
            raise CoreError("INVALID_ARGUMENT", "请提交明确的批准或拒绝")
        if session_id is None:
            session_id = self._room_storage_scope(project_id, room_id, agent_id, None)
        value, changed = self._messages.human_inputs.respond(
            RoomAddress(project_id, room_id),
            agent_id,
            session_id,
            request_id,
            answers,
            kind=kind,
            normalize=ask_answers if kind == ASK_KIND else approval_answer,
        )
        return ProviderResult(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
