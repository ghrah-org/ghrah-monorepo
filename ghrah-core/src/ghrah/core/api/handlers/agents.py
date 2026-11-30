# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""``agents`` 分组的处理器。

所有操作都经 :class:`ghrah.core.units.RuntimeRegistry` 转交给作用域单元——
Agent 的真实生命周期由 CoreUnit 承载，本层只做协议转换与错误映射。
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Any

from ghrah.protocol.interface import Handler
from ghrah.protocol.problem import Problem, ProblemCode
from ghrah.protocol.views.common import AckView, AgentIdView, Page
from ghrah.protocol.views.core import (
    AgentConfigModelPatch,
    AgentConfigPermissionReplace,
    AgentConfigUpdateView,
    AgentConfigView,
    AgentRuntimeView,
    AgentSpawnSpec,
    AgentStartView,
    AgentTemplateSpec,
    AgentView,
    ToolListView,
    ToolView,
)

from ghrah.core.api.errors import CoreApiError
from ghrah.core.api.handlers.session_write import _ok_or_raise, resolve_agent_name
from ghrah.core.api.interfaces import (
    AgentAssemblyTargetRequest,
    AgentAssemblyUpdateRequest,
    AgentConfigRequest,
    AgentConfigUpdateRequest,
    AgentCreateAssemblyRequest,
    AgentCreateFromTemplateRequest,
    AgentCreateRequest,
    AgentDeleteRequest,
    AgentGetRequest,
    AgentListRequest,
    AgentModelUpdateRequest,
    AgentRuntimeRequest,
)
from ghrah.core.read.agent_config import AgentConfigReadStore
from ghrah.core.units.registry import RuntimeRegistry
from ghrah.types.config_types import ModelOverrides

__all__ = ["make_agent_config_handlers", "make_agent_handlers"]


def _fail(capability: str, result: dict[str, Any]) -> CoreApiError:
    """把单元返回的失败结果映射成稳定错误。"""
    error = str(result.get("error") or "rejected")
    code = (
        ProblemCode.NOT_FOUND
        if "not_found" in error or "not found" in error
        else ProblemCode.FAILED_PRECONDITION
    )
    return CoreApiError(
        Problem.make(code, capability=capability, detail=error),
    )


async def _online_agents(registry: RuntimeRegistry) -> list[dict[str, Any]]:
    """读取单元的在册 Agent（``list_agents``）。"""
    result = await registry.handle_command(command="list_agents", payload={})
    if not result.get("success"):
        raise _fail("agents.list", result)
    return list((result.get("data") or {}).get("agents") or [])


def _spec_from_template(template: AgentTemplateSpec, agent_id: str | None) -> AgentSpawnSpec:
    """把模板解析成 spawn 规格。

    模板里尚未实现的策略（能力选择、审批策略）**明确拒绝**，不静默忽略。
    """
    ability = template.ability_request
    if ability is not None and (ability.packages or ability.mcp_refs or ability.surface):
        raise CoreApiError(
            Problem.make(
                ProblemCode.UNAVAILABLE,
                capability="agents.create_from_template",
                detail="ability_request 尚未实现（按包/技能选择能力）",
            ),
        )
    permission = template.permission_request
    if permission is not None and (
        permission.auto_approve
        or permission.safe_extra_commands
        or permission.safe_extra_sub_commands
    ):
        raise CoreApiError(
            Problem.make(
                ProblemCode.UNAVAILABLE,
                capability="agents.create_from_template",
                detail="permission_request 尚未实现（审批策略）",
            ),
        )
    model = template.model
    policy = template.context_policy
    return AgentSpawnSpec(
        name=template.name or template.title,
        agent_id=agent_id or "",
        manifest_ref=template.manifest_ref,
        endpoint_name=model.endpoint_name if model is not None else None,
        description=template.description,
        system_prompt=template.prompt.system_prompt if template.prompt is not None else "",
        max_iterations=policy.max_iterations if policy is not None else 10,
        communication_timeout=policy.communication_timeout if policy is not None else 300.0,
        window=policy.window if policy is not None else None,
        model_overrides=model.model_overrides if model is not None else None,
    )


def make_agent_config_handlers(
    store: AgentConfigReadStore, registry: RuntimeRegistry, *, writable: bool
) -> dict[str, Handler]:
    """配置读写处理器，直接通过各事实存储读写。"""

    def missing(capability: str, agent_id: str) -> CoreApiError:
        return CoreApiError(
            Problem.make(
                ProblemCode.NOT_FOUND, capability=capability, detail=f"agent {agent_id!r} not found"
            )
        )

    async def config(request: AgentConfigRequest) -> AgentConfigView:
        view = await store.read(request.agent_id)
        if view is None:
            raise missing("agents.config", request.agent_id)
        return view

    async def update(request: AgentConfigUpdateRequest) -> AgentConfigUpdateView:
        if not writable:
            raise CoreApiError(
                Problem.make(ProblemCode.PERMISSION_DENIED, capability="agents.update_config")
            )
        async with registry.lifecycle():
            if await store.agent_retired(request.agent_id):
                raise missing("agents.update_config", request.agent_id)
            return await apply_update(request)

    async def apply_update(request: AgentConfigUpdateRequest) -> AgentConfigUpdateView:
        agent_id = request.agent_id
        patch = request.change.root
        if isinstance(patch, AgentConfigModelPatch):
            updates = patch.model.model_dump(exclude_unset=True)
            overrides = updates.get("model_overrides")
            if overrides is not None:
                try:
                    updates["model_overrides"] = asdict(ModelOverrides(**overrides))
                except TypeError as error:
                    raise ValueError("invalid model_overrides") from error
            async with store.instances(read_only=False) as instances:
                record = (
                    await instances.update_model(
                        agent_id, updates, expected_revision=patch.expected_revision
                    )
                    if instances is not None
                    else None
                )
            if record is None:
                raise missing("agents.update_config", agent_id)
            return AgentConfigUpdateView(
                agent_id=agent_id,
                kind=patch.kind,
                revision=record.config_revision,
                effective="next_start",
            )
        permission = await store.update_policy(
            agent_id,
            patch.policy if isinstance(patch, AgentConfigPermissionReplace) else None,
            patch.expected_revision,
        )
        if permission is None:
            raise missing("agents.update_config", agent_id)
        return AgentConfigUpdateView(
            agent_id=agent_id,
            kind=patch.kind,
            revision=permission.revision,
            effective="inactive",
            permission=permission,
        )

    return {"agents.config": config, "agents.update_config": update}


def make_agent_handlers(
    registry: RuntimeRegistry, config: AgentConfigReadStore | None = None, *, writable: bool = True
) -> dict[str, Handler]:
    """构造 ``agents`` 分组处理器。

    Args:
        registry: 运行时注册表
        config: 未挂载时使用的 Agent 持久化入口
        writable: 当前作用域能否修改存储

    Returns:
        能力名到处理器的映射
    """

    async def _spawn(capability: str, spec: AgentSpawnSpec) -> AgentIdView:
        """把一份 spawn 规格落成 Core 命令。"""
        agent_id = spec.agent_id or uuid.uuid4().hex
        payload: dict[str, Any] = {
            "manifest_ref": spec.manifest_ref,
            "validate_model": spec.validate_model,
            "config": {
                "name": spec.name,
                "agent_id": agent_id,
                "endpoint_name": spec.endpoint_name,
                "description": spec.description,
                "system_prompt": spec.system_prompt,
                "max_iterations": spec.max_iterations,
                "communication_timeout": spec.communication_timeout,
                "window": spec.window,
                "context": spec.context,
                "model_overrides": spec.model_overrides,
            },
        }
        result = await registry.handle_command(
            command="spawn_agent",
            payload=payload,
        )
        if not result.get("success"):
            raise _fail(capability, result)
        return AgentIdView(agent_id=agent_id)

    async def create(request: AgentCreateRequest) -> AgentIdView:
        """创建并启动一个 Agent（单元内同步完成激活）。"""
        return await _spawn("agents.create", request.spec)

    async def create_assembly(request: AgentCreateAssemblyRequest) -> AgentStartView:
        """按装配输入 v3 创建或恢复 Agent（配置由 Core 落实例快照）。"""
        result = await registry.handle_command(
            command="create_agent_assembly",
            payload={"spec": request.spec.model_dump(mode="json")},
        )
        if not result.get("success"):
            raise _fail("agents.create_assembly", result)
        return AgentStartView.model_validate(result.get("data") or {})

    async def start_assembly(request: AgentAssemblyTargetRequest) -> AgentStartView:
        """从实例快照启动 Agent（幂等；配置不来自模板）。"""
        result = await registry.handle_command(
            command="start_agent_assembly",
            payload={"agent_id": request.agent_id},
        )
        if not result.get("success"):
            raise _fail("agents.start_assembly", result)
        return AgentStartView.model_validate(result.get("data") or {})

    async def stop_assembly(request: AgentAssemblyTargetRequest) -> AckView:
        """停止 Agent，保留实例快照（幂等）。"""
        result = await registry.handle_command(
            command="stop_agent_assembly",
            payload={"agent_id": request.agent_id},
        )
        if not result.get("success"):
            raise _fail("agents.stop_assembly", result)
        return AckView(ok=True)

    async def update_assembly(request: AgentAssemblyUpdateRequest) -> AgentStartView:
        """用新的装配输入覆盖快照并应用（在线重启，离线下次启动生效）。"""
        result = await registry.handle_command(
            command="update_agent_assembly",
            payload={
                "agent_id": request.agent_id,
                "spec": request.spec.model_dump(mode="json"),
            },
        )
        if not result.get("success"):
            raise _fail("agents.update_assembly", result)
        return AgentStartView.model_validate(result.get("data") or {})

    async def delete_assembly(request: AgentAssemblyTargetRequest) -> AckView:
        """经当前运行时或冷存储清理同一 Agent。"""
        if not writable:
            raise CoreApiError(
                Problem.make(ProblemCode.PERMISSION_DENIED, capability="agents.delete_assembly")
            )
        agent_id = request.agent_id.strip()
        if not agent_id:
            raise ValueError("agent_id is required")
        async with registry.lifecycle():
            if registry.get() is None and config is not None:
                await config.delete_offline(agent_id)
            else:
                result = await registry.try_dispatch_command(
                    command="delete_agent_assembly",
                    payload={"agent_id": agent_id},
                )
                if result is None or not result.get("success"):
                    raise _fail("agents.delete_assembly", result or {"error": "unavailable"})
        return AckView(ok=True)

    async def update_model(request: AgentModelUpdateRequest) -> AgentStartView:
        """只改实例快照里的模型段，其余配置保持不变。"""
        result = await registry.handle_command(
            command="update_agent_model",
            payload={
                "agent_id": request.agent_id,
                "endpoint_name": request.endpoint_name,
                "model_overrides": request.model_overrides,
            },
        )
        if not result.get("success"):
            raise _fail("agents.update_model", result)
        return AgentStartView.model_validate(result.get("data") or {})

    async def create_from_template(request: AgentCreateFromTemplateRequest) -> AgentIdView:
        """按模板创建 Agent：模板先解析成 spawn 规格。"""
        return await _spawn(
            "agents.create_from_template",
            _spec_from_template(request.template, request.agent_id),
        )

    async def get_agent(request: AgentGetRequest) -> AgentView:
        """读取在线 Agent 的定义与状态。"""
        agents = await _online_agents(registry)
        record = next(
            (item for item in agents if str(item.get("agent_id") or "") == request.agent_id),
            None,
        )
        if record is None:
            raise CoreApiError(
                Problem.make(
                    ProblemCode.NOT_FOUND,
                    capability="agents.get",
                    detail=f"agent {request.agent_id!r} is not online",
                ),
            )
        name = str(record.get("name") or "")
        info = await registry.handle_command(
            command="get_agent_info",
            payload={
                "agent_id": request.agent_id,
                "name": name,
            },
        )
        if not info.get("success"):
            raise _fail("agents.get", info)
        data = dict(info.get("data") or {})
        context_usage = data.get("context_usage")
        return AgentView(
            agent_id=request.agent_id,
            name=name,
            state=dict(data.get("state") or {}),
            abilities=[str(item) for item in (data.get("abilities") or [])],
            available_ability_types=[
                str(item) for item in (data.get("available_ability_types") or [])
            ],
            context_usage=(dict(context_usage) if isinstance(context_usage, dict) else None),
        )

    async def list_agents(request: AgentListRequest) -> Page[str]:
        """列出作用域内在线 Agent 的 id。"""
        agents = await _online_agents(registry)
        ids = [str(item.get("agent_id") or "") for item in agents]
        return Page[str](items=[item for item in ids if item])

    async def delete(request: AgentDeleteRequest) -> AckView:
        """停止并移除一个 Agent。"""
        # terminate_agent 的载荷需要 name（协议既有形状）；按 agent_id 解析。
        online = await _online_agents(registry)
        name = next(
            (str(item.get("name")) for item in online if item.get("agent_id") == request.agent_id),
            "",
        )
        if not name:
            raise CoreApiError(
                Problem.make(
                    ProblemCode.NOT_FOUND,
                    capability="agents.delete",
                    detail=f"agent '{request.agent_id}' is not online",
                ),
            )
        result = await registry.handle_command(
            command="terminate_agent",
            payload={
                "agent_id": request.agent_id,
                "name": name,
            },
        )
        if not result.get("success"):
            raise _fail("agents.delete", result)
        return AckView(ok=True)

    async def runtime(request: AgentRuntimeRequest) -> AgentRuntimeView:
        """读取 Agent 运行时快照。"""
        data = await registry.get_entity_runtime(agent_id=request.agent_id)
        return AgentRuntimeView(
            agent_id=request.agent_id,
            availability="online" if data.get("availability") == "online" else "offline",
            incarnation_id=data.get("incarnation_id"),
            busy=data.get("busy"),
            loaded_abilities=(
                [str(item) for item in data["loaded_abilities"]]
                if isinstance(data.get("loaded_abilities"), (list, tuple))
                else None
            ),
        )

    async def tools(request: AgentRuntimeRequest) -> ToolListView:
        """列出 Agent 当前装载的工具。"""
        agents = await _online_agents(registry)
        record = next(
            (item for item in agents if str(item.get("agent_id") or "") == request.agent_id),
            None,
        )
        if record is None:
            raise CoreApiError(
                Problem.make(
                    ProblemCode.NOT_FOUND,
                    capability="agents.tools",
                    detail=f"agent {request.agent_id!r} is not online",
                ),
            )
        info = await registry.handle_command(
            command="get_agent_info",
            payload={
                "agent_id": request.agent_id,
                "name": str(record.get("name") or ""),
            },
        )
        data = _ok_or_raise(info, "agents.tools")
        names = [str(item) for item in (data.get("abilities") or [])]
        return ToolListView(tools=[ToolView(name=item) for item in names])

    async def compact(request: AgentRuntimeRequest) -> AckView:
        """触发上下文压缩。"""
        name = await resolve_agent_name(registry, request.agent_id)
        result = await registry.handle_command(
            command="agent_compact_context",
            payload={
                "agent_id": request.agent_id,
                "agent_name": name,
            },
        )
        _ok_or_raise(result, "agents.compact")
        return AckView(ok=True)

    async def reset(request: AgentRuntimeRequest) -> AckView:
        """重置 Agent 上下文。"""
        result = await registry.handle_command(
            command="agent_reset",
            payload={"agent_id": request.agent_id},
        )
        _ok_or_raise(result, "agents.reset")
        return AckView(ok=True)

    return {
        "agents.create": create,
        "agents.create_assembly": create_assembly,
        "agents.start_assembly": start_assembly,
        "agents.stop_assembly": stop_assembly,
        "agents.update_assembly": update_assembly,
        "agents.delete_assembly": delete_assembly,
        "agents.update_model": update_model,
        "agents.create_from_template": create_from_template,
        "agents.get": get_agent,
        "agents.list": list_agents,
        "agents.delete": delete,
        "agents.runtime": runtime,
        "agents.tools": tools,
        "agents.compact": compact,
        "agents.reset": reset,
    }
