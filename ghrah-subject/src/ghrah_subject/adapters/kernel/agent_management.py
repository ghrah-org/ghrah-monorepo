"""复用 Agent 管理通道的错误与回执语义，按不同 Core 入口核定 Room 分支。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ghrah_core.message_management import MOUNT as CORE
from ghrah_core.project_runtime.manager_contract import BRANCH_DEFAULT
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient, closing_reference
from ghrah_kernel.provider import ProviderFault
from ghrah_kernel.rpc_requests import RequestError

from ...entity.common import CallContext, SubjectError
from ...entity.identifiers import resource_id
from ...entity.room_members import BranchError
from ...message_port import call_message_port


@contextmanager
def _branch_call() -> Iterator[None]:
    try:
        yield
    except ProviderFault as exc:
        raise BranchError(exc.code, str(exc), exc.effect) from exc


@dataclass(frozen=True, slots=True)
class KernelAgentManagement:
    _caller: KernelClient
    _target: str

    async def call(self, action: str, arguments: dict) -> dict:
        """转交现有管理动作，保留 Core 的错误与交付证据。"""
        try:
            handle = await self._caller.open(self._target, actions=[action])
            async with closing_reference(self._caller, handle):
                result = await self._caller.call(handle, action, arguments)
        except RequestError as exc:
            await exc.abandon(self._caller.rpc)
            raise ProviderFault(
                exc.code,
                "Core 请求交付失败",
                effect="UNKNOWN" if exc.invocation_id else "NO_EFFECT",
            ) from exc
        except RemoteError as exc:
            if exc.code.startswith("MAPPING_") or exc.code in {
                "MESSAGE_TOO_LARGE",
                "RESULT_EXPIRED",
                "STALE_REFERENCE",
                "EXPIRED",
                "REVOKED",
                "PROTOCOL_ERROR",
                "TIMED_OUT",
            }:
                evidence = exc.receipt.effect_evidence if exc.receipt else "UNKNOWN"
                effect = {
                    "PROVIDER_REPORTED_NO_EFFECT": "NO_EFFECT",
                    "PROVIDER_REPORTED_EFFECT": "EFFECT_OCCURRED",
                }.get(evidence, "UNKNOWN")
                raise ProviderFault(exc.code, "Core 结果交付失败", effect=effect) from exc
            if exc.code in ("BRANCH_NOT_FOUND", "NODE_NOT_FOUND"):
                raise SubjectError("NOT_FOUND", str(exc)) from exc
            if exc.code in {
                "INVALID_ARGUMENT",
                "NOT_FOUND",
                "AGENT_NOT_FOUND",
                "AGENT_BUSY",
                "AGENT_RETIRED",
                "ABILITY_UNAVAILABLE",
                "IDEMPOTENCY_CONFLICT",
                "AGENT_CONFIG_CONFLICT",
                "AGENT_EXECUTION_CONFLICT",
                "ACCESS_DENIED",
                "ABILITY_DENIED",
                "TOOL_UNAVAILABLE",
                "ABILITY_MEMBER_NOT_FOUND",
                "TOOL_NAME_CONFLICT",
                "INVALID_TOOL_NAME",
                "INVALID_TOOL_SELECTION",
                "SESSION_NAME_CONFLICT",
                "BRANCH_NAME_CONFLICT",
                "BRANCH_HEAD_CONFLICT",
                "BRANCH_CONFIGURATION_CONFLICT",
                "BRANCH_CHANGED",
                "BRANCH_SCOPE_CONFLICT",
                "BRANCH_ARCHIVED",
                "BRANCH_DEFAULT",
                "AGENT_STATE_UNAVAILABLE",
                "BRANCH_FORK_UNAVAILABLE",
                "ACTION_CHAIN_ARCHIVE_UNAVAILABLE",
                "ACTION_CHAIN_CORRUPT",
                "BRANCH_CONFIGURATION_UNAVAILABLE",
                "CONTEXT_BUSY",
                "CONTEXT_CONFLICT",
                "STALE_AGENT_RUN",
                "STALE_DELIVERY",
                "TURN_NOT_FOUND",
                "TURN_NOT_PAUSED",
                "WAITING_HUMAN_INPUT",
                "MODEL_UNAVAILABLE",
            }:
                raise SubjectError(exc.code, str(exc)) from exc
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果未确认") from exc
        except OSError as exc:
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果未确认") from exc
        if not isinstance(result, dict):
            raise ProviderFault("CORE_UNAVAILABLE", "Core 请求结果格式无效")
        return result

    async def read_branch(self, agent_id: str, branch_id: str | None) -> str:
        """向 Core 读取已有的可写分支，Room 仅保存其引用。"""
        scope = {"agent_id": agent_id}
        if branch_id is not None:
            scope["branch_id"] = branch_id
        with _branch_call():
            receipt = await self.call(BRANCH_DEFAULT, scope)
        if not isinstance(receipt.get("head_node_id"), str) or not receipt["head_node_id"].strip():
            raise BranchError("CORE_UNAVAILABLE", "Core 分支回执缺少 Head", "UNKNOWN")
        try:
            selected = resource_id(receipt.get("branch_id"))
        except SubjectError as exc:
            raise BranchError("CORE_UNAVAILABLE", "Core 分支回执无效", "UNKNOWN") from exc
        if branch_id is not None and selected != branch_id:
            raise BranchError("CORE_UNAVAILABLE", "Core 返回了不同的分支", "UNKNOWN")
        return selected

    async def check_branch(self, ctx: CallContext, agent_id: str, branch_id: str) -> None:
        """切换默认分支沿用消息入口、截止时间与链头检查。"""
        with _branch_call():
            result = await call_message_port(
                self._caller,
                ctx,
                CORE,
                "room_branch_check",
                {"agent_id": agent_id, "branch_id": branch_id},
            )
        value = result.value
        if (
            not isinstance(value, dict)
            or value.get("branch_id") != branch_id
            or not isinstance(value.get("head_node_id"), str)
            or not value["head_node_id"].strip()
        ):
            raise SubjectError("BRANCH_NOT_FOUND", "无法核对 Core 返回的默认分支链头")
