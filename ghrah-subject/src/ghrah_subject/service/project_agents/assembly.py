"""基于指定修订做纯装配，不访问目录、不决定工具别名。"""

import json
import re
from typing import Never

from ...entity.agent_assembly import AbilityRef, CorePayload, CreationModelOptions, SelectedMember
from ...entity.common import SubjectError
from ...entity.creation import CreationInput
from ...entity.project_agents import ProjectAgentCreateInputDTO
from ...entity.template_config import Member, Persistence, TemplateDetail, ability_package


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


def _unsupported(field: str, reason: str) -> Never:
    raise SubjectError(
        "TEMPLATE_CONFIG_UNSUPPORTED",
        f"{field} {reason}。请在「Agent 模板」中编辑并保存新修订，再选择该修订创建。",
    )


def _options(snapshot: TemplateDetail) -> CreationModelOptions | None:
    """解读历史扩展字段，只把明确定义的数值传入 Core。"""
    source = snapshot.model.model_overrides
    if source is None:
        return None
    values = json.loads(source.encoded)
    known = {"temperature", "top_p", "top_k", "max_output_tokens", "max_tokens"}
    for key, value in values.items():
        if key not in known and value is not None and value != {}:
            suffix = f".{key}" if re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}", key) else ""
            _unsupported("model.model_overrides" + suffix, "包含无法应用的扩展")

    def real(key: str, limit: int) -> float | None:
        value = values.get(key)
        if value is None:
            return None
        if type(value) not in (float, int) or not 0 <= value <= limit:
            _unsupported(f"model.model_overrides.{key}", f"须为 0 至 {limit} 的有限数值")
        return float(value)

    def integer(key: str) -> int | None:
        value = values.get(key)
        if value is not None and (type(value) is not int or not 1 <= value <= 2**31 - 1):
            _unsupported(f"model.model_overrides.{key}", "须为 1 至 2147483647 的整数")
        return value

    maximum, alias = integer("max_output_tokens"), integer("max_tokens")
    if maximum is not None and alias is not None and maximum != alias:
        _unsupported("model.model_overrides.max_tokens", "与 max_output_tokens 冲突")
    options = CreationModelOptions(
        temperature=real("temperature", 2),
        top_p=real("top_p", 1),
        top_k=integer("top_k"),
        max_output_tokens=maximum if maximum is not None else alias,
    )
    return None if options == CreationModelOptions() else options


def _check_policy(snapshot: TemplateDetail) -> None:
    """拒绝无法兑现的限制，正向路径和审批申请仅保留在模板。"""
    for index, path in enumerate(snapshot.path_request):
        if path.deny:
            _unsupported(f"path_request[{index}].deny", "不能在创建时强制实施")
    policy = snapshot.context_policy
    if not -1 <= policy.max_iterations <= 2**53 - 1:
        _unsupported("context_policy.max_iterations", "超出可执行范围")
    if not -1 <= policy.communication_timeout <= 2**53 - 1:
        _unsupported("context_policy.communication_timeout", "超出可执行范围")
    if policy.window and json.loads(policy.window.encoded):
        _unsupported("context_policy.window", "无法应用窗口设置")
    overrides = policy.overrides
    if overrides:
        if overrides.current_time_at is not None:
            _unsupported("context_policy.overrides.current_time_at", "无法应用时间注入设置")
        if overrides.include_turn_number:
            _unsupported("context_policy.overrides.include_turn_number", "无法注入轮次编号")
        if overrides.persistence not in (None, Persistence()):
            _unsupported("context_policy.overrides.persistence", "无法应用持久化设置")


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
    _check_policy(snapshot)
    return body, CorePayload(
        core_request,
        f"agent-{core_request}",
        snapshot.model.endpoint_name,
        snapshot.prompt.system_prompt,
        policy.max_iterations,
        policy.communication_timeout,
        body.abilities,
        visible,
        model_options=_options(snapshot),
    )
