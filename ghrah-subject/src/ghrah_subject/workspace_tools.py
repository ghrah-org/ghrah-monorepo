"""Subject 交付的 Workspace Ability 定义及受信执行端口。"""

from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from ghrah.ability.records import ToolRef
from ghrah.agents.managed_effects import ManagedCallAddress
from ghrah.errors import CoreError
from ghrah_core.executor_registry import ACTION, EXECUTE, PLAN, fields, tool_ref
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderResult

from .fs_tools import READONLY
from .workspace_effects import WorkspaceEffects, shell_result

CONTRACT = "ghrah.subject.workspace-tools/v1"
TARGET = "/scheme/subject/workspace-tools"
REGISTRY = "/scheme/core/executors"
PUBLISH = "publish_executor"
SCHEME = {"name": "workspace-tools", "contract": CONTRACT, "actions": [EXECUTE, PLAN]}
WORKSPACE_WRITE_KIND = "workspace_write"
WORKSPACE_SHELL_KIND = "workspace_shell"
_VERSION = "0.1.0"
_FS = "ghrah.fs"
_WRITE = ToolRef(_FS, _VERSION, "write_file")
_SHELL = ToolRef("ghrah.shell", _VERSION, "execute_command")
_READS = tuple(ToolRef(_FS, _VERSION, member) for member in READONLY)
_APPROVALS = {_WRITE: WORKSPACE_WRITE_KIND, _SHELL: WORKSPACE_SHELL_KIND}


def workspace_definitions(host: str | None) -> dict:
    """把发行版已核验的 Subject wheel 中的 Ability 定义交给 Core 目录。"""
    if host is None:
        return {}
    packages = []
    for package in (_FS, _SHELL.package):
        definition = (
            Path(__file__).parent / "ability_packages" / package.split(".")[1] / "ability.yaml"
        )
        digest = sha256(definition.read_bytes()).hexdigest()
        packages.append(
            {
                "package": package,
                "version": _VERSION,
                "definition": str(definition),
                "digest": f"sha256:{digest}",
                "readonly": [ref.member for ref in _READS if ref.package == package],
                "approvals": {
                    ref.member: kind for ref, kind in _APPROVALS.items() if ref.package == package
                },
            }
        )
    return {host: {"path": TARGET, "contract": CONTRACT, "packages": packages}}


class WorkspaceTools:
    """在 Subject 进程中登记并按每次调用的运行范围执行。"""

    def __init__(self, caller: KernelClient, effects: WorkspaceEffects, core: str | None) -> None:
        self._caller = caller
        self._effects = effects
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
            refs = [asdict(ref) for ref in (*_READS, *_APPROVALS)]
            result = await self._caller.call(handle, ACTION, {"contract": CONTRACT, "refs": refs})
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
        keys = ("ref", "address", "arguments")
        approved = action == EXECUTE and ref in _APPROVALS
        fields(args, *keys, "approval") if approved else fields(args, *keys)
        address = ManagedCallAddress.decode(args["address"])
        arguments = args["arguments"]
        if not isinstance(arguments, dict):
            raise CoreError("INVALID_ARGUMENT", "Workspace 工具参数必须是对象")
        if action == EXECUTE and ref in _READS:
            result = self._effects.read_file_tool(
                owner,
                agent=address.agent_id,
                instance=address.instance_id,
                member=ref.member,
                arguments=arguments,
            )
            return ProviderResult(result, "NO_EFFECT")
        if ref not in _APPROVALS:
            raise CoreError("ACCESS_DENIED", "Workspace 成员未获此动作许可")
        identity = self._effects.tool_identity(owner, address.agent_id, address.instance_id)
        if approved:
            approval = fields(args["approval"], "plan_id", "expires_at")
            if ref == _WRITE:
                return self._effects.file_write_execute(
                    owner, **identity, arguments=arguments, **approval
                )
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
        if ref == _WRITE:
            return self._effects.file_write_plan(owner, **identity, arguments=arguments)
        preview = self._effects.preview(
            owner,
            **identity,
            command=arguments["command"],
            working_dir=arguments.get("working_dir"),
        )
        if preview["decision"] != "allow":
            reason = preview["reason"]
            raise CoreError(reason["code"], reason["message"])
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
