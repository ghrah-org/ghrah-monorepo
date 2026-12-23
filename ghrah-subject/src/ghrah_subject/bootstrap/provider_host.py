"""核定调用上下文并将分派结果转换为公开业务值和效果证据。"""

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.provider import ProviderFault, ProviderResult

from ..entity.common import CallContext, CommandResult, QueryResult, SubjectError
from ..entity.creation import CreationError
from ..entity.room_dispatch import ChatError, ChatResult
from ..entity.room_members import BranchError
from ..results import Write
from ..routing.dispatch import Dispatcher, InvalidOutputError, output_effect
from ..serialization import encode
from ..template_protocol import ACTIONS, RESOURCE


def template_context(
    context: ProviderContext,
    scheme: str,
    action: str,
    allowed: list[str],
    observer: str,
    published: tuple[str, ...],
) -> CallContext:
    """从已核定的目标与许可构建中立上下文。"""
    resource = context.provider_object_id
    direct = scheme == "agent-templates" and resource == RESOURCE
    browser = (
        scheme == "project"
        and resource == "/browser"
        and context.principal == observer
        and action in published
    )
    if (
        not context.principal
        or action not in ACTIONS
        or action not in allowed
        or not (direct or browser)
    ):
        raise SubjectError("ACCESS_DENIED", "调用者没有模板动作许可")
    return CallContext(context.principal, resource, context.invocation_id, context.deadline)


async def invoke_template(
    dispatcher: Dispatcher, ctx: CallContext, action: str, arguments: dict
) -> ProviderResult:
    """业务内容和内核效果证据分开交付。"""
    if action not in ACTIONS:
        raise SubjectError("ACCESS_DENIED", "动作不属于模板入口")
    result = await invoke_project(dispatcher, ctx, action, arguments)
    if isinstance(result, Write):
        return ProviderResult(result.value, "EFFECT_OCCURRED" if result.changed else "NO_EFFECT")
    return ProviderResult(result, "NO_EFFECT")


async def invoke_project(
    dispatcher: Dispatcher, ctx: CallContext, action: str, arguments: dict
) -> dict | Write | ProviderResult:
    """各域共用分派出口，显式拆开命令结果和效果，保留受理后异常的证据。"""
    try:
        result = await dispatcher.invoke(ctx, action, arguments)
    except (CreationError, BranchError, ChatError) as exc:
        raise ProviderFault(exc.code, str(exc), effect=exc.effect) from exc
    except InvalidOutputError as exc:
        raise ProviderFault("INTERNAL_ERROR", str(exc), effect=exc.effect) from exc
    try:
        if isinstance(result, ChatResult):
            return ProviderResult(encode(result.value), result.effect)
        if isinstance(result, CommandResult):
            return Write(encode(result.value), result.changed)
        return encode(result.value if isinstance(result, QueryResult) else result)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        effect = output_effect(type(result), result)
        raise ProviderFault("INTERNAL_ERROR", "Subject 结果编码失败", effect=effect) from exc
