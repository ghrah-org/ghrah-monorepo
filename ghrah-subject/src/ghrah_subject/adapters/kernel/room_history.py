"""沿用 Core 的历史读取授权、截止时间和效果证据，仅投影已声明字段。"""

from base64 import b64decode
from dataclasses import dataclass

from ghrah_core.message_management import MOUNT
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault

from ...entity.common import CallContext
from ...entity.room_history import (
    DetailBlock,
    HistoryTurn,
    RoomChatReadInputDTO,
    Transcript,
    TurnSummary,
)
from ...message_port import call_message_port
from ...serialization import encode, project_fields


def _page(request: RoomChatReadInputDTO, raw: dict) -> Transcript:
    if not isinstance(raw["turns"], list):
        raise ValueError("轮次页无效")
    turns = []
    for row in raw["turns"]:
        if (
            not isinstance(row, dict)
            or row.get("project_id", request.project_id) != request.project_id
        ):
            raise ValueError("轮次归属无效")
        kind = TurnSummary if request.summary or row.get("detail_pending") is True else HistoryTurn
        turns.append(project_fields(kind, dict(row, agent_name="")))
    return Transcript(tuple(turns), raw["next_before"], raw["archive_through"])


@dataclass(frozen=True, slots=True)
class KernelTranscriptReader:
    caller: KernelClient

    async def read(
        self, ctx: CallContext, request: RoomChatReadInputDTO
    ) -> Transcript | DetailBlock:
        """保留 Core 对原室、轮次或投递与版本的核验，不重新编码详情字节。"""
        args = {
            "project_id": request.project_id,
            "room_id": request.room_id,
            "before": request.before,
        }
        if request.summary:
            args["summary"] = True
        if request.detail is not None:
            args["detail"] = encode(request.detail)
        response = await call_message_port(self.caller, ctx, MOUNT, "room_transcript_read", args)
        raw = response.value
        try:
            if not isinstance(raw, dict) or any(
                raw.get(k, args[k]) != args[k] for k in ("project_id", "room_id")
            ):
                raise ValueError("历史范围不符")
            if request.detail is None:
                return _page(request, raw)
            part = project_fields(DetailBlock, raw)
            if request.detail.version is not None and part.version != request.detail.version:
                raise ProviderFault(
                    "STALE_REFERENCE", "轮次详情已更新，请重新读取", effect="NO_EFFECT"
                )
            size = len(b64decode(part.data, validate=True))
            if (
                not part.version
                or part.offset != request.detail.offset
                or not 0 < size <= 24576
                or (part.next_offset is not None and part.next_offset != part.offset + size)
            ):
                raise ValueError("详情分块无效")
            return part
        except (TypeError, ValueError, KeyError, RecursionError) as exc:
            raise ProviderFault(
                "CORE_UNAVAILABLE", "无法核对 Room 历史", effect="NO_EFFECT"
            ) from exc
