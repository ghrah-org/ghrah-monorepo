"""为 Subject 的共用执行端口装配 Workspace 与受管 Shell。"""

from dataclasses import asdict, dataclass
from hashlib import sha256

from ghrah.legacy.ability.host import HostCall, HostOffer
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan
from ghrah.legacy.errors import CoreError
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault

from .ability_hosts import HostRegistration, SubjectHosts
from .agent_access import ProjectAgentAccess
from .workspace_ability import CONTRACT, REQUEST_WRITE, SHELL, WRITE
from .workspace_effects import WorkspaceEffects, shell_result
from .workspace_host import WorkspaceHost


@dataclass(frozen=True, slots=True)
class ShellHost:
    """保留 Shell 的独立试算和审批，复用 Workspace 的运行身份核对。"""

    workspace: WorkspaceHost

    def describe(self) -> HostOffer:
        """仅提供受管 Shell。"""
        return HostOffer(CONTRACT, (SHELL,))

    def plan(self, call: HostCall) -> dict:
        """向 Core 提供当前命令、沙箱范围及计划标识。"""
        owner, identity = self.workspace.prepare(call)
        preview = self.workspace.effects.preview(
            owner,
            **identity,
            command=call.arguments["command"],
            working_dir=call.arguments.get("working_dir"),
        )
        if preview["decision"] != "allow":
            reason = preview["reason"]
            raise CoreError(reason["code"], reason["message"])
        return {
            "command": call.arguments["command"],
            **{
                key: preview[key]
                for key in ("cwd", "plan_id", "read_roots", "write_roots", "timeout_ms")
            },
        }

    async def invoke(self, call: HostCall) -> JsonValue:
        """核对批准和真实的启动效果后交付命令结果。"""
        if call.ref != SHELL or not isinstance(call.approval, ApprovedPlan):
            raise CoreError("ACCESS_DENIED", "Shell 缺少原调用批准")
        owner, identity = self.workspace.prepare(call)
        address = call.address
        call_id = sha256(
            f"{address.turn_id}:{address.model_step}:{address.position}".encode()
        ).hexdigest()
        command = call.arguments["command"]
        result = await self.workspace.effects.execute(
            owner,
            **identity,
            **asdict(call.approval),
            call_id=call_id,
            command=command,
            working_dir=call.arguments.get("working_dir"),
        )
        if result.reported_effect != "EFFECT_OCCURRED":
            raise ProviderFault("TOOL_EFFECT_UNKNOWN", "缺少 Shell 执行效果证据")
        return shell_result(command, result.value)


def workspace_hosts(
    caller: KernelClient, effects: WorkspaceEffects, access: ProjectAgentAccess, core: str | None
) -> SubjectHosts:
    """以原有的服务身份与契约共同发布文件操作和 Shell。"""
    workspace = WorkspaceHost(effects, access)
    shell = ShellHost(workspace)
    return SubjectHosts(
        caller,
        core,
        CONTRACT,
        (
            HostRegistration(
                workspace,
                workspace.plan,
                approvals=(WRITE,),
                requests=(REQUEST_WRITE,),
                effectful=(WRITE, REQUEST_WRITE),
            ),
            HostRegistration(shell, shell.plan, approvals=(SHELL,), effectful=(SHELL,)),
        ),
    )
