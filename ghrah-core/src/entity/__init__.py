"""Core 的中性实体：跨层只传递这里定义的值对象与结果信封。"""

from entity.common import (
    ActionOutcome,
    CallContext,
    Effect,
    JsonValue,
)
from entity.executor import (
    ApprovalGrant,
    CallerIdentity,
    ExecutionReply,
    ExecutionRequest,
    ExecutorInstance,
    LifecycleCommand,
    ManagedAddress,
    OpenedHandle,
    PlanRequest,
    PublisherPackage,
    PublisherRegistration,
    PublisherTarget,
    RegisterExecutorCommand,
    ToolReference,
)

__all__ = [
    "ActionOutcome",
    "ApprovalGrant",
    "CallContext",
    "CallerIdentity",
    "Effect",
    "ExecutionReply",
    "ExecutionRequest",
    "ExecutorInstance",
    "JsonValue",
    "LifecycleCommand",
    "ManagedAddress",
    "OpenedHandle",
    "PlanRequest",
    "PublisherPackage",
    "PublisherRegistration",
    "PublisherTarget",
    "RegisterExecutorCommand",
    "ToolReference",
]
