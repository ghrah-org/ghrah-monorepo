"""执行器登记领域的值对象：发行者、实例、受管调用与端口回执。"""

from collections.abc import Callable
from dataclasses import dataclass

from ghrah.entity.common import InputDTO, JsonValue
from ghrah.legacy.errors import CoreError


@dataclass(frozen=True, slots=True)
class RegisterExecutorInputDTO(InputDTO):
    """登记执行器能力包引用的输入。"""

    contract: str
    refs: list[dict[str, str]]


@dataclass(frozen=True, slots=True)
class AdmitExecutorInputDTO(InputDTO):
    """接纳执行器实例的输入。"""

    service: str
    domain_id: str
    generation: int


@dataclass(frozen=True, slots=True)
class WithdrawExecutorInputDTO(InputDTO):
    """撤回执行器实例接纳的输入。"""

    service: str
    domain_id: str
    generation: int


@dataclass(frozen=True, slots=True)
class ToolReference:
    """能力包成员的精确版本身份。"""

    package: str
    version: str
    member: str

    def as_wire(self) -> dict[str, str]:
        """按宿主间协议字段输出引用。"""
        return {"package": self.package, "version": self.version, "member": self.member}


@dataclass(frozen=True, slots=True)
class PublisherPackage:
    """一个待登记到受信目录的执行器能力包。"""

    package: str
    version: str
    digest: str
    definition: str
    readonly: tuple[str, ...]
    approvals: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class PublisherTarget:
    """一个受信执行器主体可打开的端口路径、契约与能力包。"""

    path: str
    contract: str
    packages: tuple[PublisherPackage, ...]


@dataclass(frozen=True, slots=True)
class PublisherRegistration:
    """执行器主体与其核定配置的对应关系。"""

    principal: str
    target: PublisherTarget


@dataclass(frozen=True, slots=True)
class ExecutorInstance:
    """获接纳的执行器实例身份、调用域和代次。"""

    principal: str
    domain_id: str
    generation: int

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, str) or not value for value in (self.principal, self.domain_id)
        ):
            raise CoreError("INVALID_ARGUMENT", "执行器实例身份无效")
        if type(self.generation) is not int or self.generation <= 0:
            raise CoreError("INVALID_ARGUMENT", "执行器接纳代次必须为正数")


@dataclass(frozen=True, slots=True)
class CallerIdentity:
    """执行器登记调用者的中性身份；不携带协议上下文。"""

    principal: str
    caller_domain_id: str | None


@dataclass(frozen=True, slots=True)
class RegisterExecutorCommand:
    """登记动作的已解析输入。"""

    contract: str
    refs: tuple[ToolReference, ...]


@dataclass(frozen=True, slots=True)
class LifecycleCommand:
    """接纳或撤回动作的已解析输入。"""

    action: str
    principal: str
    domain_id: str
    generation: int


@dataclass(frozen=True, slots=True)
class ManagedAddress:
    """受管工具调用地址；由服务原样转交给运行时端口。"""

    agent_id: str
    instance_id: str
    room_id: str | None
    branch_id: str
    delivery_id: str
    turn_id: str
    generation: int
    model_step: int
    position: int
    binding_id: str

    def as_wire(self) -> dict[str, JsonValue]:
        """按宿主间协议字段输出地址。"""
        return {
            "agent_id": self.agent_id,
            "instance_id": self.instance_id,
            "room_id": self.room_id,
            "branch_id": self.branch_id,
            "delivery_id": self.delivery_id,
            "turn_id": self.turn_id,
            "generation": self.generation,
            "model_step": self.model_step,
            "position": self.position,
            "binding_id": self.binding_id,
        }


@dataclass(frozen=True, slots=True)
class ApprovalGrant:
    """一次受管调用的计划批准凭据。"""

    plan_id: str
    expires_at: int

    def as_wire(self) -> dict[str, JsonValue]:
        """按宿主间协议字段输出批准凭据。"""
        return {"plan_id": self.plan_id, "expires_at": self.expires_at}


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """组件执行回调收到的中性请求。"""

    tool: ToolReference
    address: ManagedAddress
    arguments: dict[str, JsonValue]
    approval: ApprovalGrant | None
    authorize: Callable[[], None]


@dataclass(frozen=True, slots=True)
class PlanRequest:
    """组件计划回调收到的中性请求。"""

    tool: ToolReference
    address: ManagedAddress
    arguments: dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class OpenedHandle:
    """打开执行器端口后的回执。"""

    handle_id: str
    domain_id: str
    contract: str


@dataclass(frozen=True, slots=True)
class ExecutionReply:
    """运行时端口等待得到的执行回执。"""

    delivery_status: str
    effect_evidence: str
    value: JsonValue = None
    error_code: str | None = None
    error_message: str | None = None
