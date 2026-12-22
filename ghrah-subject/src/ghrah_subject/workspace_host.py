"""以 Subject 的实例归属和运行绑定裁定本机文件操作。"""

from dataclasses import asdict, dataclass

from ghrah.legacy.ability.host import HostCall, HostOffer
from ghrah.legacy.ability.records import JsonValue
from ghrah.legacy.agents.entity.tool_approval import DirectPlan
from ghrah.legacy.errors import CoreError
from ghrah_kernel.provider import ProviderFault

from .agent_access import ProjectAgentAccess
from .storage import SubjectError
from .workspace_ability import CONTRACT, PAGED_READS, READS, REQUEST_WRITE, WRITE
from .workspace_effects import WorkspaceEffects


@dataclass(frozen=True, slots=True)
class WorkspaceHost:
    """同一组文件操作服务多个项目，每次从受信运行地址确定资源范围。"""

    effects: WorkspaceEffects
    access: ProjectAgentAccess

    def describe(self) -> HostOffer:
        """发布本机文件系统的读取、分页和受管写入操作。"""
        return HostOffer(CONTRACT, (*READS, WRITE, REQUEST_WRITE))

    def prepare(self, call: HostCall) -> tuple[str, dict]:
        """核对受信身份并准备文件操作与 Shell 共用的运行范围。"""
        owner = call.caller_domain_id
        if not owner:
            raise CoreError("ACCESS_DENIED", "Workspace 调用缺少受信调用域")
        call.authorize()
        address = call.address
        identity = asdict(self.access.for_instance(address.agent_id, address.instance_id))
        self.effects.prepare(owner, **identity)
        return owner, identity

    def plan(self, call: HostCall) -> dict:
        """在申请写入审批前，先核对当前 Workspace 的文件权限。"""
        if call.ref == REQUEST_WRITE and call.approval is None:
            try:
                owner, identity = self.prepare(call)
                return self.effects.file_write_ruling(owner, **identity, arguments=call.arguments)
            except (CoreError, SubjectError, ProviderFault) as exc:
                if exc.code != "ACCESS_DENIED" or (
                    isinstance(exc, ProviderFault) and exc.effect != "NO_EFFECT"
                ):
                    raise
                return {"decision": "DENY", "reason": str(exc), "requestable": False}
        if call.ref != WRITE or call.approval is not None:
            raise CoreError("ACCESS_DENIED", "仅允许试算未批准的文件写入")
        owner, identity = self.prepare(call)
        return self.effects.file_write_plan(owner, **identity, arguments=call.arguments).value

    async def invoke(self, call: HostCall) -> JsonValue:
        """读取后复核归属，写入前复核原计划和当前权限。"""
        if call.ref in READS and call.approval is None:
            owner, identity = self.prepare(call)
            result = await self.effects.read_file_page(
                owner,
                **identity,
                member=call.ref.member,
                arguments=call.arguments,
                paged=call.ref in PAGED_READS,
            )
            call.authorize()
            if (
                asdict(self.access.for_instance(call.address.agent_id, call.address.instance_id))
                != identity
            ):
                raise CoreError("ACCESS_DENIED", "读取期间项目归属改变")
            return result
        if call.ref not in (WRITE, REQUEST_WRITE) or call.approval is None:
            raise CoreError("ACCESS_DENIED", "文件成员或原调用批准无效")
        owner, identity = self.prepare(call)
        if isinstance(call.approval, DirectPlan):
            if call.ref != REQUEST_WRITE:
                raise CoreError("ACCESS_DENIED", "旧版文件写入需要审批")
            receipt = self.effects.file_create_direct(
                owner, **identity, arguments=call.arguments, plan=call.approval
            )
        else:
            receipt = self.effects.file_write_execute(
                owner, **identity, arguments=call.arguments, **asdict(call.approval)
            )
        if receipt.reported_effect != "EFFECT_OCCURRED":
            raise ProviderFault("TOOL_EFFECT_UNKNOWN", "缺少文件写入效果证据")
        return receipt.value
