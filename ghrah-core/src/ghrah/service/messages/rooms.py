"""Room 消息域应用服务：受理文本、读取对话、归档与人工输入响应。"""

from base64 import b64encode
from hashlib import sha256

from ghrah.entity.common import ActionOutcome
from ghrah.entity.messages import (
    ROOM_INPUT_ASK,
    ROOM_INPUT_KINDS,
    ROOM_INPUT_WORKSPACE_SHELL,
    ROOM_INPUT_WORKSPACE_WRITE,
)
from ghrah.legacy.ability.requests import OPERATION_REQUEST
from ghrah.legacy.agents.service.ask import ASK_KIND, ask_answers
from ghrah.legacy.agents.service.tool_approval import approval_answer
from ghrah.legacy.communication.records import BranchTarget, DeliveryView, RoomAddress
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from ghrah.ports.messages import RoomRuntime
from ghrah.service.agents.views import PAGE_SIZE, history_before
from ghrah.service.messages.room_views import (
    encode_room_payload,
    turn_detail_wire,
    turn_page,
)
from ghrah.service.messages.views import receipt_payload, submission

DETAIL_BYTES = 24 * 1024
SENDER = "project-room-viewer"


class RoomService:
    """在 Room 运行时端口上编排消息受理、详情读取与人工确认。"""

    def __init__(self, runtime: RoomRuntime) -> None:
        """持有 Room 消息读写端口。"""
        self._runtime = runtime

    def append(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        client_request_id: str,
        allow_new: bool,
        branch_id: str,
        text: str = "",
        blocks: list | None = None,
        purpose: str = "task",
        target_turn_id: str | None = None,
    ) -> ActionOutcome:
        """受理已核定的单收件人文本，或回放已提交的回执。"""
        if type(allow_new) is not bool:
            raise CoreError("INVALID_ARGUMENT", "Room 受理模式无效")
        identifier(branch_id, "Room 投递分支标识")
        receipt = self._runtime.accept_external(
            SENDER,
            (BranchTarget(agent_id, branch_id),),
            submission(client_request_id, text, blocks, purpose, target_turn_id),
            room=RoomAddress(project_id, room_id),
            allow_new=allow_new,
        )
        payload = receipt_payload(receipt)
        target = self._runtime.read_branch(agent_id, branch_id)
        effect = "EFFECT_OCCURRED" if receipt.created else "NO_EFFECT"
        return ActionOutcome(
            {
                **payload,
                "branch_head": {
                    "branch_id": target.branch_id,
                    "head_node_id": target.head_node_id,
                },
            },
            effect,
        )

    def check_branch(
        self,
        *,
        agent_id: str,
        branch_id: str,
    ) -> ActionOutcome:
        """确认目标分支可写，并向 Branch 调用者返回当前链头。"""
        identifier(branch_id, "Room 投递分支标识")
        branch = self._runtime.require_writable(agent_id, branch_id)
        value = {"branch_id": branch.branch_id, "head_node_id": branch.head_node_id}
        return ActionOutcome(value, "NO_EFFECT")

    def read(
        self,
        *,
        project_id: str,
        room_id: str,
        before: str | None = None,
        summary: bool = False,
        detail: dict | None = None,
    ) -> ActionOutcome:
        """读取轮次摘要页，或按偏移读取指定轮次的详情。"""
        room = RoomAddress(project_id, room_id)
        if type(summary) is not bool:
            raise CoreError("INVALID_ARGUMENT", "Room 摘要模式无效")
        if detail is not None:
            if summary or before is not None:
                raise CoreError("INVALID_ARGUMENT", "Room 详情不可与分页模式同时使用")
            return self._detail(room, detail)
        cursor = history_before(before)
        through = self._runtime.archive_through(room)
        after = through if cursor is None or cursor > through + 1 else 0
        rows = self._runtime.turns(
            room,
            before=cursor,
            after=after,
            limit=PAGE_SIZE + 1,
        )
        tools, inputs = ({}, {}) if summary else self._details(room, rows)
        page = turn_page(rows, tools=tools, inputs=inputs, summary=summary)
        return ActionOutcome(
            {
                **page,
                "next_before": page["next_before"] or (str(after + 1) if after else None),
                "archive_through": str(through),
            },
            "NO_EFFECT",
        )

    def _detail(self, room: RoomAddress, detail: dict) -> ActionOutcome:
        """校验详情地址与版本后返回一段有界载荷。"""
        if (
            not isinstance(detail, dict)
            or not {"agent_id", "offset"} <= detail.keys()
            or len({"turn_id", "delivery_id"} & detail.keys()) != 1
            or (detail.keys() - {"agent_id", "turn_id", "delivery_id", "offset", "version"})
        ):
            raise CoreError("INVALID_ARGUMENT", "Room 详情参数无效")
        offset, version = detail["offset"], detail.get("version")
        if type(offset) is not int or offset < 0 or (offset and not isinstance(version, str)):
            raise CoreError("INVALID_ARGUMENT", "Room 详情偏移无效")
        agent_id = detail["agent_id"]
        identifier(agent_id, "Agent 标识")
        if "delivery_id" in detail:
            identifier(detail["delivery_id"], "投递标识")
            turn = self._runtime.delivery(agent_id, detail["delivery_id"])
        else:
            identifier(detail["turn_id"], "轮次标识")
            turn = self._runtime.turn(agent_id, detail["turn_id"])
        if turn.message.room != room:
            raise CoreError("NOT_FOUND", "Room 内没有该轮次")
        tools, inputs = self._details(room, (turn,))
        payload = encode_room_payload(turn_detail_wire(turn, tools, inputs))
        actual = sha256(payload).hexdigest()
        if version is not None and version != actual:
            raise CoreError("STALE_REFERENCE", "轮次详情已更新，请重新读取")
        if offset >= len(payload):
            raise CoreError("INVALID_ARGUMENT", "Room 详情偏移超出范围")
        end = min(offset + DETAIL_BYTES, len(payload))
        return ActionOutcome(
            {
                "version": actual,
                "offset": offset,
                "next_offset": end if end < len(payload) else None,
                "data": b64encode(payload[offset:end]).decode("ascii"),
            },
            "NO_EFFECT",
        )

    def _details(self, room: RoomAddress, rows: tuple[DeliveryView, ...]) -> tuple[dict, dict]:
        """读取一批轮次的工具状态与待处理人工输入投影。"""
        turn_ids = tuple(row.turn_id for row in rows if row.delivery.position == 0)
        tools = self._runtime.tool_statuses(room, turn_ids)
        asks = self._runtime.pending_inputs(room, turn_ids, kind=ASK_KIND)
        inputs = {
            turn_id: {
                "request_id": request["request_id"],
                "expires_at": request["expires_at"],
                "questions": request["prompt"]["questions"],
            }
            for turn_id, request in asks.items()
        }
        for kind, fields in (
            (OPERATION_REQUEST, ("principal", "operation", "effects", "target", "impact")),
            (
                ROOM_INPUT_WORKSPACE_WRITE,
                ("file_path", "bytes", "overwrite", "preview", "truncated"),
            ),
            (
                ROOM_INPUT_WORKSPACE_SHELL,
                ("command", "cwd", "read_roots", "write_roots", "timeout_ms"),
            ),
        ):
            approvals = self._runtime.pending_inputs(room, turn_ids, kind=kind)
            inputs.update(
                {
                    turn_id: {
                        "kind": kind,
                        "request_id": request["request_id"],
                        "expires_at": request["expires_at"],
                        **{key: request["prompt"][key] for key in fields},
                        **{
                            key: request["prompt"][key]
                            for key in ("request_reason", "reason")
                            if key in request["prompt"]
                        },
                    }
                    for turn_id, request in approvals.items()
                }
            )
        return tools, inputs

    def archive(self, *, project_id: str, room_id: str) -> ActionOutcome:
        """手动归档已完成的旧轮次。"""
        changed = self._runtime.archive_history(RoomAddress(project_id, room_id))
        return ActionOutcome(
            {"changed": changed},
            "EFFECT_OCCURRED" if changed else "NO_EFFECT",
        )

    def respond(
        self,
        *,
        project_id: str,
        room_id: str,
        agent_id: str,
        request_id: str,
        answers: list | dict | None,
        kind: str = ROOM_INPUT_ASK,
    ) -> ActionOutcome:
        """提交答复并按原分支队首预约继续。"""
        if kind not in ROOM_INPUT_KINDS:
            raise CoreError("INVALID_ARGUMENT", "人类输入请求种类无效")
        if kind != ASK_KIND and answers is None:
            raise CoreError("INVALID_ARGUMENT", "请提交明确的批准或拒绝")
        value, changed = self._runtime.respond(
            RoomAddress(project_id, room_id),
            agent_id,
            request_id,
            answers,
            kind=kind,
            normalize=ask_answers if kind == ASK_KIND else approval_answer,
        )
        return ActionOutcome(value, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
