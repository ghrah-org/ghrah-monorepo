"""上下文写操作、摘要检查点与幂等回执。"""

import json
import logging
import sqlite3
from dataclasses import asdict
from typing import Annotated

from ghrah.ability.access import AbilityAccess
from ghrah.ability.records import MAX_MODEL_TOOLS
from ghrah.agents.action_chain import ActionBranch
from ghrah.agents.branch_configuration import BranchConfiguration, BranchToolChoice
from ghrah.agents.branch_tools import (
    pin_branch_bindings,
    resolve_branch_tools,
    select_branch_tools,
    tool_candidates,
    validate_tool_selection,
)
from ghrah.agents.directory import AgentDirectory
from ghrah.agents.model_options import ModelOptions
from ghrah.agents.retirement import require_live_agent
from ghrah.communication.records import RoomAddress
from ghrah.communication.service import MessageService
from ghrah.errors import CoreError
from ghrah.persistence.database import transaction
from ghrah.validation import identifier, text_value
from pydantic import Field, TypeAdapter, ValidationError

_logger = logging.getLogger(__name__)

_TOOL_SELECTION = TypeAdapter(Annotated[list[BranchToolChoice], Field(max_length=MAX_MODEL_TOOLS)])


class ContextOperations:
    """持久保存分支管理操作及幂等回执。"""

    def __init__(
        self,
        db: sqlite3.Connection,
        agents: AgentDirectory,
        messages: MessageService,
        abilities: AbilityAccess,
    ) -> None:
        self._db, self._agents, self._messages = db, agents, messages
        self._abilities = abilities

    def _replay(
        self,
        agent_id: str,
        request_id: str,
        action: str,
        signature: str,
    ) -> dict | None:
        identifier(request_id, "请求标识")
        row = self._db.execute(
            "SELECT action, signature, value FROM context_requests "
            "WHERE agent_id = ? AND request_id = ?",
            (agent_id, request_id),
        ).fetchone()
        if row is None:
            return None
        if row["action"] != action or row["signature"] != signature:
            raise CoreError("IDEMPOTENCY_CONFLICT", "请求标识已经用于另一项上下文操作")
        return json.loads(row["value"])

    def _remember(
        self, agent_id: str, request_id: str, action: str, signature: str, state: str, value: dict
    ) -> None:
        self._db.execute(
            "INSERT INTO context_requests VALUES (?, ?, ?, ?, ?, ?)",
            (agent_id, request_id, action, signature, state, json.dumps(value)),
        )

    def create_branch(
        self, agent_id: str, name: str, request_id: str, *, room: RoomAddress | None = None
    ) -> tuple[dict, bool]:
        """从空根创建一个具名分支，使用创建时的 Agent 默认配置。"""
        text_value(name, "分支名称", max_length=128)
        name = name.strip()
        if name.startswith("room/"):
            raise CoreError("INVALID_ARGUMENT", "分支名称使用了 Room 的保留前缀")
        signature = (
            f"room/branch:{name}"
            if room is None
            else "room/scoped-branch:" + json.dumps([room.project_id, room.room_id, name])
        )
        with transaction(self._db):
            replay = self._replay(agent_id, request_id, "create", signature)
            if replay is not None:
                return replay, False
            require_live_agent(self._db, agent_id)
            configuration = self._branch_defaults(agent_id)
            branch, base_node_id = self._messages.action_chains.create_from_init(
                agent_id, name, configuration, room=room
            )
            value = {**asdict(branch), "base_node_id": base_node_id}
            self._remember(agent_id, request_id, "create", signature, "done", value)
            return value, True

    def _branch_defaults(self, agent_id: str) -> BranchConfiguration:
        agent = self._agents.get(agent_id)
        policy = self._db.execute(
            "SELECT max_iterations, communication_timeout FROM project_agent_sources "
            "WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        return BranchConfiguration(
            model_endpoint=agent.model_endpoint,
            system_prompt=agent.system_prompt,
            max_iterations=policy["max_iterations"] if policy else -1,
            communication_timeout=policy["communication_timeout"] if policy else 300.0,
            abilities=self._abilities.granted_members(agent_id),
            bindings=(),
            tool_mode="inherit",
            model_options=ModelOptions.model_validate(agent.model_options),
        )

    def ensure_default_branch(
        self, agent_id: str, *, room: RoomAddress | None = None
    ) -> tuple[ActionBranch, bool]:
        """取得稳定默认分支，Room 新分支从 Agent 已有空根派生。"""
        if room is not None:
            self._agents.project_agent(room.project_id, agent_id)
        chains = self._messages.action_chains
        with transaction(self._db):
            if room is None:
                return chains.ensure_default(agent_id)
            if branch := chains.room_default(agent_id, room):
                return branch, False
            require_live_agent(self._db, agent_id)
            branch, _ = chains.create_from_init(
                agent_id,
                "main",
                self._branch_defaults(agent_id),
                room=room,
                room_default=True,
            )
            return branch, True

    def attach_room_branch(
        self, agent_id: str, branch_id: str, room: RoomAddress
    ) -> tuple[ActionBranch, bool]:
        """由 Core 在同一事务核对 Agent、Project 和分支历史。"""
        with transaction(self._db):
            self._agents.project_agent(room.project_id, agent_id)
            require_live_agent(self._db, agent_id)
            return self._messages.action_chains.attach_room(agent_id, branch_id, room)

    def fork(
        self,
        agent_id: str,
        branch_id: str,
        node_id: str,
        name: str,
        request_id: str,
        *,
        terminal_only: bool = False,
        checked: bool = False,
    ) -> tuple[dict, bool]:
        """从来源分支的节点派生新分支，保留原分支的进度。"""
        text_value(name, "分支名称", max_length=128)
        name = name.strip()
        keys = [branch_id, node_id, name]
        mode = ["turn_end"] if terminal_only else ["checked"] if checked else []
        signature = json.dumps([*keys, *mode])
        with transaction(self._db):
            replay = self._replay(agent_id, request_id, "fork", signature)
            if replay is not None:
                return replay, False
            branch = self._messages.action_chains.fork(
                agent_id,
                branch_id,
                node_id,
                name,
                terminal_only=terminal_only,
                checked=checked,
            )
            value = asdict(branch)
            self._remember(agent_id, request_id, "fork", signature, "done", value)
            return value, True

    def update_branch(
        self,
        agent_id: str,
        branch_id: str,
        *,
        name: str | None,
        expected_name: str | None,
        archive: bool,
        room_bound: bool,
        default_branch: str | None,
    ) -> tuple[dict, bool]:
        """事务内核对写入权限并更新分支展示元数据。"""
        identifier(branch_id, "分支标识")
        with transaction(self._db):
            require_live_agent(self._db, agent_id)
            chains = self._messages.action_chains
            if archive and name is None and expected_name is None:
                branch, changed = chains.archive(
                    agent_id, branch_id, room_bound=room_bound, default_branch=default_branch
                )
            elif not archive and name is not None and expected_name is not None:
                text_value(name, "分支名称", max_length=128)
                text_value(expected_name, "原分支名称", max_length=128)
                branch, changed = chains.rename(agent_id, branch_id, expected_name, name.strip())
            else:
                raise CoreError("INVALID_ARGUMENT", "请选择重命名或归档")
            return asdict(branch), changed

    def configuration(self, agent_id: str, branch_id: str) -> dict:
        """读取该 Agent 分支的当前配置和来源节点。"""
        identifier(branch_id, "分支标识")
        with transaction(self._db):
            snapshot = self._messages.action_chains.configuration(agent_id, branch_id)
            config = snapshot.configuration
            tools = resolve_branch_tools(self._abilities, agent_id, config)
            claimed = self._messages.tool_policies.latest(agent_id, branch_id)
            support = None
            if claimed and claimed["source_node_id"] == snapshot.source_node_id:
                support = claimed["supports_tool_calls"]
            if config.model_options.tools is False:
                support = False
            limitation = (
                "TEXT_ONLY_POLICY"
                if config.tool_mode == "text_only"
                else "ENDPOINT_TOOLS_UNSUPPORTED"
                if support is False
                else None
            )
            return {
                **snapshot.wire(),
                "tools": [tool.wire(self._abilities) for tool in tools.rows],
                "tool_candidates": tool_candidates(self._abilities, agent_id),
                "tool_resolution": {
                    "mode": config.tool_mode,
                    "source": "agent_default" if config.tool_mode == "inherit" else "branch",
                    "endpoint": config.model_endpoint,
                    "endpoint_supports_tools": support,
                    "declaration_limit": limitation,
                },
                "last_claim": claimed,
            }

    def configure(
        self,
        agent_id: str,
        branch_id: str,
        expected_head: str,
        configuration: dict,
        request_id: str,
        *,
        tool_selection: list[dict] | None = None,
        tool_policy_editable: bool = True,
    ) -> tuple[dict, bool]:
        """按预期分支头幂等保存配置及本次选择需要的 Agent 绑定。"""
        identifier(branch_id, "分支标识")
        identifier(expected_head, "预期分支头")
        try:
            config = BranchConfiguration.model_validate(configuration)
            choices = (
                _TOOL_SELECTION.validate_python(tool_selection)
                if tool_selection is not None
                else None
            )
        except ValidationError as exc:
            raise CoreError("INVALID_ARGUMENT", "分支配置字段无效") from exc
        if choices is None and config.tool_mode != "override" and config.bindings:
            raise CoreError("INVALID_TOOL_SELECTION", "仅显式覆盖可以保存工具绑定")
        identity = [branch_id, expected_head, config.model_dump(mode="json")]
        if choices is not None:
            identity.append([choice.model_dump(mode="json") for choice in choices])
        signature = json.dumps(identity)
        with transaction(self._db):
            replay = self._replay(agent_id, request_id, "configure_branch", signature)
            if replay is not None:
                return replay, False
            require_live_agent(self._db, agent_id)
            chains = self._messages.action_chains
            previous = chains.configuration(agent_id, branch_id)
            if previous.head_node_id != expected_head:
                raise CoreError("BRANCH_HEAD_CONFLICT", "分支头已经变化，请刷新配置")
            if not tool_policy_editable and (
                choices is not None
                or (config.tool_mode, config.abilities, config.bindings)
                != (
                    previous.configuration.tool_mode,
                    previous.configuration.abilities,
                    previous.configuration.bindings,
                )
            ):
                raise CoreError("ACCESS_DENIED", "修改分支工具策略需要 Agent 工具绑定权限")
            bindings_changed = False
            if choices is not None:
                config, bindings_changed = select_branch_tools(
                    self._abilities, agent_id, config, choices
                )
            config = pin_branch_bindings(self._abilities, agent_id, previous.configuration, config)
            validate_tool_selection(self._abilities, agent_id, previous.configuration, config)
            snapshot, changed = chains.configure(agent_id, branch_id, expected_head, config)
            value = snapshot.wire()
            self._remember(agent_id, request_id, "configure_branch", signature, "done", value)
            return value, changed or bindings_changed
