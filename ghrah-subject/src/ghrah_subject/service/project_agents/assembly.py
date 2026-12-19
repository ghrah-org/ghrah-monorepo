"""基于指定修订做纯装配，不访问目录、不决定工具别名。"""

from ...entity.agent_assembly import AbilityRef, CorePayload, SelectedMember
from ...entity.common import SubjectError
from ...entity.creation import CreationInput
from ...entity.project_agents import ProjectAgentCreateInputDTO
from ...entity.template_config import Member, TemplateDetail, ability_package


def exact(item: Member | SelectedMember | AbilityRef) -> AbilityRef:
    """旧内核快照的空版本沿用历史启动版本。"""
    if isinstance(item, AbilityRef):
        ref = item
    else:
        package = ability_package(item.namespace, item.name)
        version = item.version
        if version is None and item.ability_type == "kernel":
            version = "0.1.0"
        if not version or not item.member.startswith(package + "."):
            raise SubjectError("INVALID_ARGUMENT", "能力成员引用无效")
        ref = AbilityRef(package, version, item.member[len(package) + 1 :], item.type)
    if not all(v.strip() for v in (ref.package, ref.version, ref.member)):
        raise SubjectError("INVALID_ARGUMENT", "能力成员引用无效")
    return ref


def identity(request: ProjectAgentCreateInputDTO, visible: tuple[AbilityRef, ...]) -> CreationInput:
    """同号比较只依赖原意图的候选集合，显式空选与缺省全选有别。"""
    if request.abilities is None:
        chosen = visible
    else:
        chosen = tuple(sorted(exact(item) for item in request.abilities))
        if len(set(chosen)) != len(chosen):
            raise SubjectError("INVALID_ARGUMENT", "能力成员不能重复")
    return CreationInput(
        request.project_id,
        request.template_id,
        request.template_revision,
        request.name,
        request.description,
        chosen,
    )


def assemble(
    request: ProjectAgentCreateInputDTO, snapshot: TemplateDetail, core_request: str
) -> tuple[CreationInput, CorePayload]:
    """精确匹配全部候选和选中子集，稳定排序后冻结首次输入。"""
    if (request.template_id, request.template_revision) != (
        snapshot.template_id,
        snapshot.revision,
    ):
        raise SubjectError("NOT_FOUND", "模板或修订不存在")
    available = {exact(item): item for item in snapshot.available_members}
    if len(available) != len(snapshot.available_members):
        raise SubjectError("INVALID_ARGUMENT", "模板能力成员不能重复")
    visible = tuple(sorted(available))
    body = identity(request, visible)
    if not available.keys() >= set(body.abilities):
        raise SubjectError("INVALID_ARGUMENT", "所选能力不属于该模板修订")
    for item in request.abilities or ():
        if isinstance(item, SelectedMember):
            original = available[exact(item)]
            if (original.namespace, original.name, original.ability_type) != (
                item.namespace,
                item.name,
                item.ability_type,
            ):
                raise SubjectError("INVALID_ARGUMENT", "所选能力不属于该模板修订")
    policy = snapshot.context_policy
    return body, CorePayload(
        core_request,
        f"agent-{core_request}",
        snapshot.model.endpoint_name,
        snapshot.prompt.system_prompt,
        policy.max_iterations,
        policy.communication_timeout,
        body.abilities,
        visible,
    )
