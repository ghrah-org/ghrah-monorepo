"""Subject 交付的 Workspace Ability 定义及受信执行端口。"""

from dataclasses import asdict
from hashlib import sha256

from ghrah.ability.host import HostCall
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.agents.tool_approval import ApprovedPlan, DirectPlan
from ghrah.errors import CoreError
from ghrah_core.executor_registry import ACTION, EXECUTE, PLAN, fields, tool_ref
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

from .agent_access import ProjectAgentAccess
from .storage import SubjectError
from .workspace_ability import APPROVALS, CONTRACT, READS, REQUEST_WRITE, SHELL, WRITE
from .workspace_effects import WorkspaceEffects, shell_result
from .workspace_host import WorkspaceHost

REGISTRY = "/scheme/ability/default"
PUBLISH = "publish_executor"
SCHEME = {"name": "workspace-tools", "contract": CONTRACT, "actions": [EXECUTE, PLAN]}


class WorkspaceTools:
    """在 Subject 进程中登记并按每次调用的运行范围执行。"""

    def __init__(
        self,
        caller: KernelClient,
        effects: WorkspaceEffects,
        access: ProjectAgentAccess,
        core: str | None,
    ) -> None:
        self._caller = caller
        self._effects = effects
        self._access = access
        self._host = WorkspaceHost(effects, access)
        self._core = Subject("ghrah", core, "service").ref if core is not None else None

    def permits(self, principal: str) -> bool:
        """执行端口仅接纳发行版选定的 Core 服务。"""
        return self._core == principal

    async def publish(self) -> ProviderResult:
        """用 Subject 自己的 Kernel 会话发布精确的只读和审批成员。"""
        if self._core is None:
            return ProviderResult({"changed": False}, "NO_EFFECT")
        handle = await self._caller.open(REGISTRY, actions=[ACTION])
        try:
            offer = self._host.describe()
            refs = [asdict(ref) for ref in (*offer.refs, SHELL)]
            result = await self._caller.call(
                handle, ACTION, {"contract": offer.contract, "refs": refs, "expected_revision": 0}
            )
            return ProviderResult(result, "NO_EFFECT")
        finally:
            await self._caller.close(handle)

    async def invoke(self, context: ProviderContext, action: str, args: dict) -> ProviderResult:
        """核验受信调用，依精确成员执行读取、试算或经批准的效果。"""
        owner = context.caller_domain_id
        if not self.permits(context.principal) or owner is None:
            raise CoreError("ACCESS_DENIED", "Workspace 调用需要受信 Core 实例")
        if not isinstance(args, dict):
            raise CoreError("INVALID_ARGUMENT", "Workspace 调用参数必须是对象")
        ref = tool_ref(args.get("ref"))
        if action not in (EXECUTE, PLAN) or (
            ref not in APPROVALS
            and ref != REQUEST_WRITE
            and (action != EXECUTE or ref not in READS)
        ):
            raise CoreError("ACCESS_DENIED", "Workspace 成员未获此动作许可")
        keys = ("ref", "address", "arguments")
        direct = action == EXECUTE and ref == REQUEST_WRITE and "direct_plan" in args
        approved = action == EXECUTE and (ref in APPROVALS or ref == REQUEST_WRITE) and not direct
        if direct:
            fields(args, *keys, "direct_plan")
            if not isinstance(args["direct_plan"], str):
                raise CoreError("INVALID_ARGUMENT", "直接新建计划无效")
        elif approved:
            fields(args, *keys, "approval")
        else:
            fields(args, *keys)
        address = ManagedCallAddress.decode(args["address"])
        arguments = args["arguments"]
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_ARGUMENT", "Workspace 工具参数必须是对象")
        approval = fields(args["approval"], "plan_id", "expires_at") if approved else None

        def authorize() -> None:
            if not self.permits(context.principal) or context.caller_domain_id != owner:
                raise CoreError("ACCESS_DENIED", "Workspace 调用域已失效")

        try:
            if ref in self._host.describe().refs:
                call = HostCall(
                    ref,
                    address,
                    arguments,
                    authorize,
                    DirectPlan(args["direct_plan"])
                    if direct
                    else ApprovedPlan(**approval)
                    if approval
                    else None,
                    caller_domain_id=owner,
                )
                if action == PLAN:
                    return ProviderResult(self._host.plan(call), "NO_EFFECT")
                value = await self._host.invoke(call)
                return ProviderResult(
                    value, "EFFECT_OCCURRED" if ref in (WRITE, REQUEST_WRITE) else "NO_EFFECT"
                )
            if ref != SHELL:
                raise CoreError("ACCESS_DENIED", "未知 Workspace 成员")
            identity = asdict(self._access.for_instance(address.agent_id, address.instance_id))
            self._effects.prepare(owner, **identity)
            return await self._shell(owner, identity, address, arguments, approval)
        except (SubjectError, ProviderFault) as exc:
            if exc.code in ("WORKSPACE_UNAVAILABLE", "STORAGE_UNAVAILABLE") and (
                isinstance(exc, SubjectError) or exc.effect == "NO_EFFECT"
            ):
                raise ProviderFault("TOOL_UNAVAILABLE", str(exc), effect="NO_EFFECT") from exc
            raise

    async def _shell(
        self,
        owner: str,
        identity: dict,
        address: ManagedCallAddress,
        arguments: dict,
        approval: dict | None,
    ) -> ProviderResult:
        if approval is not None:
            call_id = sha256(
                f"{address.turn_id}:{address.model_step}:{address.position}".encode()
            ).hexdigest()
            result = await self._effects.execute(
                owner,
                **identity,
                **approval,
                call_id=call_id,
                command=arguments["command"],
                working_dir=arguments.get("working_dir"),
            )
            return ProviderResult(
                shell_result(arguments["command"], result.value), result.reported_effect
            )
        preview = self._effects.preview(
            owner,
            **identity,
            command=arguments["command"],
            working_dir=arguments.get("working_dir"),
        )
        if preview["decision"] != "allow":
            reason = preview["reason"]
            raise SubjectError(reason["code"], reason["message"])
        return ProviderResult(
            {
                "command": arguments["command"],
                **{
                    key: preview[key]
                    for key in ("cwd", "plan_id", "read_roots", "write_roots", "timeout_ms")
                },
            },
            "NO_EFFECT",
        )
