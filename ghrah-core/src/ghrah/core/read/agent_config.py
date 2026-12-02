# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""按作用域读取 Agent 实例配置、授权、权限与运行摘要。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ghrah.protocol.ability_control import AbilityGrantView
from ghrah.protocol.permission_control import (
    PermissionEffectiveView,
    PermissionGrantScopeView,
    PermissionMode,
    PermissionPolicy,
    PermissionPolicyView,
)
from ghrah.protocol.views.core import (
    AgentConfigAbilityView,
    AgentConfigContextView,
    AgentConfigCoreOnlyView,
    AgentConfigGrantView,
    AgentConfigModelView,
    AgentConfigOperationView,
    AgentConfigPathView,
    AgentConfigPermissionView,
    AgentConfigPersistenceView,
    AgentConfigPromptView,
    AgentConfigScriptView,
    AgentConfigSectionView,
    AgentConfigSkillView,
    AgentConfigStateView,
    AgentConfigView,
    AgentSurfaceSpec,
)

from ghrah.ability.access.errors import AccessError
from ghrah.ability.execution.directory import WorkingDirectory, WorkingDirectoryError
from ghrah.ability.permissions.authority.model import deployment_roots, intersect_roots
from ghrah.core.agents import AgentInstanceRecord, AgentInstanceStore, config_from_snapshot
from ghrah.core.read.ability import AbilityReadStore, AbilityUnavailableError
from ghrah.core.units.registry import RuntimeRegistry

if TYPE_CHECKING:
    from ghrah.core.runtime_storage import RuntimeStorage
    from ghrah.core.unit import CoreUnitConfig


def snapshot_config(record: AgentInstanceRecord, deployment: CoreUnitConfig) -> AgentConfigView:
    """从已保存快照与可信部署配置投影 Agent 配置。"""
    config = config_from_snapshot(record.config)
    persistence = None
    context = config.context
    if context is not None:
        persistence = AgentConfigPersistenceView(
            type=context.persistence_type,
            compress=context.persistence_compress,
            auto_persist=context.auto_persist,
            root_dir=context.persistence_root_dir,
            run_id=context.persistence_run_id,
        )
    paths: list[AgentConfigPathView] = []
    for item in record.members:
        request = item.get("permissions") or {}
        # 成员的写权限标志并未保存每条路径的读写轴。
        access: Literal["read", "unknown"] = (
            "read" if request.get("fs_read_only") or request.get("fs_write") is False else "unknown"
        )
        for field, deny in (("allowed_paths", False), ("denied_paths", True)):
            paths.extend(
                AgentConfigPathView(root=root, access=access, deny=deny, member=item.get("member"))
                for root in (request.get(field) or [])
            )
    return AgentConfigView(
        agent_id=record.agent_id,
        name=record.name,
        description=config.description,
        config_revision=record.config_revision,
        model=AgentConfigModelView(
            endpoint_name=config.endpoint_name,
            model_overrides=(
                asdict(config.model_overrides) if config.model_overrides is not None else None
            ),
        ),
        prompt=AgentConfigPromptView(system_prompt=config.system_prompt),
        context=AgentConfigContextView(
            max_iterations=config.max_iterations,
            communication_timeout=config.communication_timeout,
            window=asdict(config.window) if config.window is not None else None,
            persistence=persistence,
        ),
        ability=AgentConfigAbilityView(
            surface=AgentSurfaceSpec.model_validate(record.surface) if record.surface else None,
            mcp_refs=record.mcp_refs,
        ),
        paths=paths,
        permission=deployment_permission(deployment),
        core_only=AgentConfigCoreOnlyView(
            workspace_root=config.workspace_root or "",
            cluster_context_injection=config.cluster_context_injection,
            environment_context_injection=config.environment_context_injection,
        ),
        sections={"config": AgentConfigSectionView(availability="available")},
    )


def deployment_permission(deployment: CoreUnitConfig) -> AgentConfigPermissionView:
    """返回当前部署实际采用的兼容审批配置。"""
    return AgentConfigPermissionView(
        auto_approve=list(deployment.auto_approve_abilities),
        require_approval_by_default=deployment.require_approval_by_default,
        safe_extra_commands=list(deployment.safe_extra_commands),
        safe_extra_sub_commands=[
            (command, list(subcommands))
            for command, subcommands in deployment.safe_extra_sub_commands
        ],
        authority_mode=deployment.permission_authority,
        effective_unavailable="filesystem_scope_unavailable",
    )


def _grant(item: AbilityGrantView) -> AgentConfigGrantView:
    axes = {axis.member: axis for axis in item.axes}
    operations = []
    for member in item.members:
        axis = axes.get(f"operations/{member}")
        operations.append(
            AgentConfigOperationView(
                key=member,
                visible=axis.visible if axis else True,
                available=axis.available if axis else True,
            )
        )
    skills: dict[str, AgentConfigSkillView] = {}
    for address in item.content:
        parts = address.split("/")
        if len(parts) < 2 or parts[0] != "skill":
            continue
        key = parts[1]
        skill = skills.get(key)
        if skill is None:
            axis = axes.get(f"skill/{key}")
            skill = AgentConfigSkillView(key=key, visible=axis.visible if axis else True)
            skills[key] = skill
        if len(parts) == 4 and parts[2] == "scripts":
            axis = axes.get(address)
            skill.scripts.append(
                AgentConfigScriptView(
                    key=parts[3],
                    visible=axis.visible if axis else True,
                    exec=axis.available if axis else False,
                )
            )
    return AgentConfigGrantView(
        alias=item.alias,
        instance_id=item.instance_id,
        revision=item.revision,
        operations=operations,
        skills=list(skills.values()),
        allowed_roots=item.roots,
        shell_write_roots=item.shell_write_roots,
    )


class AgentConfigReadStore:
    """直接从只读连接与当前注册表组装详情，读请求不会启动运行单元。"""

    def __init__(
        self,
        config: Callable[[], CoreUnitConfig],
        abilities: AbilityReadStore,
        storage: RuntimeStorage,
        runtime: RuntimeRegistry,
    ) -> None:
        self._config = config
        self._abilities = abilities
        self._storage = storage
        self._runtime = runtime

    def deployment(self) -> CoreUnitConfig:
        """返回只读组装使用的可信部署配置。"""
        return self._config()

    async def working_directory(self, agent_id: str) -> WorkingDirectory | None:
        """在线使用本次绑定，离线只解析下次启动配置。"""
        provider = self.deployment().working_directory_provider
        if provider is None:
            return None
        run = self._runtime.run_id_for(agent_id)
        if run is None:
            return await provider(agent_id)
        directory = self._runtime.working_directory_for(agent_id, run)
        if directory is None:
            raise WorkingDirectoryError("Agent working directory is not bound to the current run")
        return directory

    @asynccontextmanager
    async def instances(self, *, read_only: bool) -> AsyncIterator[AgentInstanceStore | None]:
        """打开已存在的实例库。"""
        path = self._config().agent_instances_path
        if not path:
            yield None
            return
        try:
            Path(path).stat()
        except FileNotFoundError:
            yield None
            return
        store = AgentInstanceStore(path, read_only=read_only)
        await store.start()
        try:
            yield store
        finally:
            await store.close()

    async def delete_offline(self, agent_id: str) -> None:
        """用绑定的持久化权威删除 Agent，不挂载 Core 或消息运行时。"""
        from ghrah.core.agents.deletion import delete_agent_data

        async with self._storage.reserve_offline():
            deployment = self._config()
            relations = deployment.ability_store
            if relations is None:
                relations = await self._abilities.store(create=True)
            async with self.instances(read_only=False) as instances:
                await delete_agent_data(agent_id, relations=relations, instances=instances)

    async def agent_retired(self, agent_id: str) -> bool:
        """从授权关系库核对稳定 ID 的持久删除标记。"""
        relations = self._config().ability_store
        if relations is not None:
            return await relations.agent_retired(agent_id)
        return await self._abilities.agent_retired(agent_id)

    async def read(self, agent_id: str) -> AgentConfigView | None:
        """返回按可信作用域聚合的配置详情。"""
        deployment = self._config()
        async with self.instances(read_only=True) as store:
            record = await store.get(agent_id) if store is not None else None
        runtime = await self._runtime.get_entity_runtime(agent_id=agent_id)
        online = runtime.get("availability") == "online"
        if record is None and not online:
            return None
        try:
            admin = await self._abilities.admin(agent_id=agent_id)
        except AccessError, AbilityUnavailableError:
            admin = None
        assembled = admin is not None and admin.lifecycle.state != "unassembled"
        if record is None:
            view = AgentConfigView(agent_id=agent_id, permission=deployment_permission(deployment))
            view.sections["config"] = AgentConfigSectionView(
                availability="unassembled", reason="instance_snapshot_missing"
            )
        else:
            view = snapshot_config(record, deployment)
        if admin is None:
            view.sections["ability"] = AgentConfigSectionView(availability="unavailable")
        else:
            view.ability.grants = [_grant(item) for item in admin.grants]
            view.ability.revision = admin.revision
            view.ability.bound_tools = [tool.name for tool in admin.bound_tools]
            view.sections["ability"] = AgentConfigSectionView(
                availability="available" if assembled else "unassembled"
            )
        try:
            saved_policy = await self._abilities.permission_policy(agent_id=agent_id)
        except AccessError as error:
            view.sections["permission"] = AgentConfigSectionView(
                availability="unassembled" if error.code == "not_found" else "unavailable",
                reason=error.code,
            )
        except AbilityUnavailableError:
            view.sections["permission"] = AgentConfigSectionView(
                availability="unavailable", reason="policy_store_unavailable"
            )
        else:
            view.permission.saved_policy = saved_policy
            view.sections["permission"] = AgentConfigSectionView(availability="available")
            if admin is not None and assembled:
                ceiling = deployment_roots(
                    deployment.workspace_root, deployment.ability_filesystem_roots
                )
                view.permission.effective = PermissionEffectiveView(
                    ceiling=list(ceiling),
                    scopes=[
                        PermissionGrantScopeView(
                            alias=grant.alias,
                            grant=grant.roots,
                            effective=list(intersect_roots(tuple(grant.roots), ceiling)),
                        )
                        for grant in admin.grants
                    ],
                    mode=saved_policy.policy.mode if saved_policy.policy else PermissionMode.NORMAL,
                    policy_revision=saved_policy.revision,
                    ability_revision=admin.revision,
                )
                view.permission.effective_unavailable = None
        catalog = await self._storage.chain.meta(agent_id=agent_id)
        tools = runtime.get("loaded_abilities")
        if online and isinstance(tools, (list, tuple)):
            view.ability.loaded_tools = [str(tool) for tool in tools]
        directory_path = None
        if online and deployment.working_directory_provider is not None:
            try:
                directory = await self.working_directory(agent_id)
                if directory is not None and directory.path is not None:
                    await directory.verify(())
                    directory_path = str(directory.path)
            except WorkingDirectoryError:
                pass
        view.state = AgentConfigStateView(
            working_directory=directory_path,
            availability="online" if online else "offline",
            incarnation_id=runtime.get("incarnation_id"),
            busy=runtime.get("busy"),
            active_session_id=catalog.active_session_id,
            session_count=len(catalog.sessions),
        )
        return view

    async def update_policy(
        self, agent_id: str, policy: PermissionPolicy | None, expected_revision: int
    ) -> PermissionPolicyView | None:
        """转交给关系库的策略条件写入口。"""
        if self._runtime.run_id_for(agent_id) is None:
            async with self.instances(read_only=True) as store:
                if store is None or await store.get(agent_id) is None:
                    return None
        return await self._abilities.update_permission_policy(
            agent_id=agent_id, policy=policy, expected_revision=expected_revision
        )
