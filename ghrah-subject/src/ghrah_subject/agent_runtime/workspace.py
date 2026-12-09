"""Core 到 Subject Workspace 的受信运行绑定和批准后执行。"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from ghrah.ability.builtin.fs_tools import WorkspaceFileScope
from ghrah.ability.records import JsonValue, ToolHandler, ToolRef
from ghrah.agents.directory import AgentRun
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.workspace_approval import WORKSPACE_SHELL_KIND, approved_plan
from ghrah.core import Core
from ghrah.errors import CoreError
from ghrah_kernel.client import RemoteError
from ghrah_kernel.kernel_client import KernelClient
from jsonschema import Draft202012Validator, ValidationError

type ShellApproval = Callable[[dict], Awaitable[bool]]


async def call_provider(
    caller: KernelClient,
    path: str,
    action: str,
    payload: dict,
    *,
    timeout_ms: int,
    effectful: bool = False,
) -> dict:
    """调用有界的受信端口，按 Kernel 等待预算读取结果。"""
    submitted = False
    try:
        handle = await caller.open(path, actions=[action])
        try:
            submitted = True
            invocation = await caller.invoke(handle, action, payload, timeout_ms=timeout_ms)
            try:
                async with asyncio.timeout(timeout_ms / 1000 + 2):
                    while True:
                        try:
                            reply = await caller.wait(invocation, timeout_ms=min(timeout_ms, 3000))
                            break
                        except RemoteError as exc:
                            if exc.code != "WAIT_TIMEOUT":
                                raise
            except TimeoutError, asyncio.CancelledError:
                with suppress(RemoteError, OSError):
                    await caller.cancel(invocation)
                raise
            finally:
                await caller.close(invocation)
        finally:
            await caller.close(handle)
    except (RemoteError, OSError, TimeoutError) as exc:
        if submitted and effectful:
            raise CoreError("TOOL_EFFECT_UNKNOWN", "无法确认 Workspace 工具执行结果") from exc
        raise CoreError("WORKSPACE_UNAVAILABLE", "Workspace 服务不可用") from exc
    delivered = reply.delivery_status == "DELIVERED" and isinstance(reply.value, dict)
    no_effect = reply.effect_evidence in ("NOT_DISPATCHED", "PROVIDER_REPORTED_NO_EFFECT")
    if effectful:
        if (reply.error or not delivered) and not no_effect:
            raise CoreError("TOOL_EFFECT_UNKNOWN", "无法确认 Workspace 工具执行结果")
        if (
            delivered
            and reply.error is None
            and reply.effect_evidence != "PROVIDER_REPORTED_EFFECT"
        ):
            raise CoreError("TOOL_EFFECT_UNKNOWN", "Workspace 工具回执缺少效果证据")
    if reply.error is not None:
        raise CoreError(reply.error.code, reply.error.message)
    if not delivered:
        raise CoreError("WORKSPACE_UNAVAILABLE", "Workspace 返回结果不可用")
    return reply.value


class WorkspaceClient:
    """供受信 Agent 宿主在就绪时接入 Project Workspace。"""

    def __init__(
        self,
        caller: KernelClient,
        mount: str,
        approve_shell: ShellApproval | None = None,
        *,
        shell_room_approval: bool = False,
    ) -> None:
        self._caller = caller
        self._mount = mount.rstrip("/")
        self._approve = approve_shell
        self.shell_room_approval = shell_room_approval
        self._runs: dict[AgentRun, str] = {}

    @property
    def shell_enabled(self) -> bool:
        """Shell 工具须有可用的人工批准入口。"""
        return self.shell_room_approval or self._approve is not None

    def active(self, agent_id: str) -> bool:
        """当前宿主是否已经为该 Agent 建立项目运行绑定。"""
        return any(run.agent_id == agent_id for run in self._runs)

    def _path(self, run: AgentRun, project: str) -> str:
        return f"{self._mount}/projects/{project}/agents/{run.agent_id}/workspace"

    async def start(self, project: str, run: AgentRun) -> dict:
        """在 Agent 就绪时固定该实例的 cwd。"""
        if self._runs.get(run, project) != project:
            raise CoreError("ACCESS_DENIED", "Agent 已绑定到其他 Project")
        result = await call_provider(
            self._caller,
            self._path(run, project),
            "workspace_run_start",
            {"instance_id": run.instance_id},
            timeout_ms=3000,
        )
        self._runs[run] = project
        return result

    async def stop(self, run: AgentRun, *, project: str | None = None) -> None:
        """停止指定实例的 Workspace 路径授权。"""
        target = project or self._runs.get(run)
        if target is not None:
            await call_provider(
                self._caller,
                self._path(run, target),
                "workspace_run_stop",
                {"instance_id": run.instance_id},
                timeout_ms=3000,
            )
        self._runs.pop(run, None)

    async def _invoke(
        self,
        run: AgentRun,
        action: str,
        arguments: dict,
        *,
        timeout_ms: int = 3000,
        effectful: bool = False,
    ) -> dict:
        project = self._runs.get(run)
        if project is None:
            raise CoreError("WORKSPACE_UNAVAILABLE", "Agent 未绑定 Project Workspace")
        path = self._path(run, project)
        if action == "workspace_shell_execute":
            path += "/shell"
        return await call_provider(
            self._caller,
            path,
            action,
            {"instance_id": run.instance_id, **arguments},
            timeout_ms=timeout_ms,
            effectful=effectful,
        )

    async def file_scope(self, run: AgentRun) -> WorkspaceFileScope:
        """读取文件能力所用的同一 Agent 启动目录和当前读写授权。"""
        result = await self._invoke(run, "workspace_file_scope", {})
        return WorkspaceFileScope(
            Path(result["cwd"]),
            tuple(map(Path, result["read_roots"])),
            tuple(map(Path, result["write_roots"])),
            result["revision"],
        )

    async def preview(self, run: AgentRun, cwd: str | None = None) -> dict:
        """试算当前运行的 Shell 执行范围。"""
        return await self._invoke(run, "workspace_permission_preview", {"working_dir": cwd})

    async def file_write_plan(self, run: AgentRun, arguments: dict) -> dict:
        """试算原文件写入参数的实际 Workspace 目标和快照。"""
        return await self._invoke(run, "workspace_file_write_plan", {"arguments": arguments})

    async def file_write_execute(
        self, run: AgentRun, arguments: dict, plan_id: str, expires_at: int
    ) -> dict:
        """将获批计划提交给 Workspace 执行并读取原调用回执。"""
        return await self._invoke(
            run,
            "workspace_file_write_execute",
            {"arguments": arguments, "plan_id": plan_id, "expires_at": expires_at},
            effectful=True,
        )

    async def shell_plan(self, run: AgentRun, arguments: dict[str, JsonValue]) -> dict:
        """试算持久批准所绑定的命令、目录和实际挂载。"""
        command = arguments["command"]
        view = await self._invoke(
            run,
            "workspace_permission_preview",
            {"working_dir": arguments.get("working_dir"), "command": command},
        )
        if view["decision"] != "allow":
            reason = view["reason"]
            raise CoreError(reason["code"], reason["message"])
        return {
            "command": command,
            **{
                key: view[key]
                for key in ("cwd", "plan_id", "read_roots", "write_roots", "timeout_ms")
            },
        }

    async def _execute_approved_shell(
        self, core: Core, call: ManagedCallAddress, run: AgentRun, arguments: dict[str, JsonValue]
    ) -> JsonValue:
        decision = core.messages.human_inputs.decision(
            call.turn_id, call.model_step, call.position, kind=WORKSPACE_SHELL_KIND
        )
        plan_id, expires_at = approved_plan(decision)
        assert decision is not None
        call_id = sha256(f"{call.turn_id}:{call.model_step}:{call.position}".encode()).hexdigest()
        result = await self._invoke(
            run,
            "workspace_shell_execute",
            {
                "command": arguments["command"],
                "working_dir": arguments.get("working_dir"),
                "call_id": call_id,
                "plan_id": plan_id,
                "expires_at": expires_at,
            },
            timeout_ms=decision["prompt"]["timeout_ms"] + 5000,
            effectful=True,
        )
        return _shell_result(arguments["command"], result)

    def shell_handler(self, core: Core, ref: ToolRef, schema: dict) -> ToolHandler:
        """将 Shell 内核件的工具调用接到审批和 Workspace。"""
        validator = Draft202012Validator(schema)

        async def invoke(run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
            try:
                validator.validate(arguments)
            except ValidationError as exc:
                raise CoreError("INVALID_ARGUMENT", "Shell 调用参数不符合定义") from exc
            managed_call = core.active_managed_call(run)
            if managed_call is not None and self.shell_room_approval:
                return await self._execute_approved_shell(core, managed_call, run, arguments)
            if self._approve is None:
                raise CoreError("HUMAN_INPUT_UNAVAILABLE", "Shell 调用需要 Room 审批入口")
            command = arguments["command"]
            if (
                not command.strip()
                or "\0" in command
                or len(json.dumps(command, ensure_ascii=False).encode("utf-8")) > 8192
            ):
                raise CoreError("INVALID_ARGUMENT", "Shell 命令无效或超过长度限制")
            call_id = uuid4().hex
            preview = await self.preview(run, arguments.get("working_dir"))
            if preview["decision"] != "allow":
                return _shell_result(
                    command,
                    {
                        "project_id": preview["project_id"],
                        "agent_id": run.agent_id,
                        "instance_id": run.instance_id,
                        "call_id": call_id,
                        "backend": preview["backend"],
                        "started": False,
                        "actual": None,
                        "outcome": "denied",
                        "reason": preview["reason"],
                    },
                )
            try:
                async with asyncio.timeout(60):
                    approved = await self._approve(
                        {**preview, "call_id": call_id, "command": command}
                    )
            except TimeoutError as exc:
                raise CoreError("TOOL_TIMEOUT", "Shell 审批超时") from exc
            if not approved:
                raise CoreError("ACCESS_DENIED", "Shell 执行未获批准")
            if (
                core.agents.get(run.agent_id).instance_id != run.instance_id
                or not core.abilities.explain(run.agent_id, ref).allowed
            ):
                raise CoreError("ACCESS_DENIED", "Shell 能力授权或运行实例已改变")
            result = await self._invoke(
                run,
                "workspace_shell_execute",
                {
                    "command": command,
                    "working_dir": arguments.get("working_dir"),
                    "call_id": call_id,
                    "plan_id": preview["plan_id"],
                },
                timeout_ms=preview["timeout_ms"] + 5000,
            )
            return _shell_result(command, result)

        return invoke


def _shell_result(command: str, result: dict) -> dict:
    # 保留已发布的旧版工具结果字段，附加实际执行回执。
    return {
        "exit_code": result.get("exit_code", -1),
        "stdout": result.get("stdout", ""),
        "stderr": result.get("stderr", result.get("reason", {}).get("message", "")),
        "timed_out": result.get("timed_out", False),
        "command": command,
        "working_dir": (result.get("actual") or {}).get("cwd", ""),
        "receipt": {
            key: value
            for key, value in result.items()
            if key
            not in {
                "exit_code",
                "stdout",
                "stderr",
                "timed_out",
            }
        },
    }


def workspace_client(config: dict, caller: KernelClient) -> WorkspaceClient | None:
    """从发行版声明装配可选 Workspace 和 Shell 审批入口。"""
    mount, approval = config.get("workspace_mount"), config.get("shell_approval")
    room_approval = config.get("workspace_shell_approval", False)
    if type(room_approval) is not bool:
        raise ValueError("workspace_shell_approval 必须是布尔值")
    for key, value in (("workspace_mount", mount), ("shell_approval", approval)):
        if value is not None and (not isinstance(value, str) or not value.startswith("/")):
            raise ValueError(f"{key} 必须是绝对 Scheme 路径")
    if not mount:
        if approval or room_approval:
            raise ValueError("Shell 审批需要 workspace_mount")
        return None

    async def approve(payload: dict) -> bool:
        result = await call_provider(caller, approval, "approve_shell", payload, timeout_ms=55_000)
        return result.get("approved") is True

    return WorkspaceClient(
        caller, mount, approve if approval else None, shell_room_approval=room_approval
    )
