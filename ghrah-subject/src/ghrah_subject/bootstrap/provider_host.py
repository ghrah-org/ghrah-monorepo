"""两个模板入口共享授权检查和效果回执封装。"""

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.provider import ProviderFault, ProviderResult

from ..entity.common import CallContext, SubjectError
from ..entity.creation import CreationError
from ..entity.project_agents import ProjectAgentCreateOutputDTO
from ..entity.template_config import TemplateWrite
from ..results import Write
from ..routing.actions import Action
from ..routing.dispatch import Dispatcher
from ..routing.template_models import encode
from ..template_protocol import RESOURCE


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
    if not context.principal or action not in allowed or not (direct or browser):
        raise SubjectError("ACCESS_DENIED", "调用者没有模板动作许可")
    return CallContext(context.principal, resource, context.invocation_id, context.deadline)


async def invoke_template(
    dispatcher: Dispatcher, ctx: CallContext, action: str, arguments: dict
) -> ProviderResult:
    """业务内容和内核效果证据分开交付。"""
    result = await dispatcher.invoke(ctx, action, arguments)
    if isinstance(result, TemplateWrite):
        return ProviderResult(
            encode(result.value), "EFFECT_OCCURRED" if result.changed else "NO_EFFECT"
        )
    return ProviderResult(result, "NO_EFFECT")


async def invoke_creation(
    dispatcher: Dispatcher, context: ProviderContext, path: str, arguments: dict
) -> Write:
    """受理后的错误按已观察的效果交付，避免落入通用无效果分支。"""
    ctx = CallContext(context.principal, path, context.invocation_id, context.deadline)
    try:
        result = await dispatcher.invoke(ctx, Action.PROJECT_AGENT_CREATE, arguments)
    except CreationError as exc:
        raise ProviderFault(exc.code, str(exc), effect=exc.effect) from exc
    if not isinstance(result, ProjectAgentCreateOutputDTO):
        raise TypeError("项目创建返回类型不符")
    return Write(encode(result.value), result.changed)
