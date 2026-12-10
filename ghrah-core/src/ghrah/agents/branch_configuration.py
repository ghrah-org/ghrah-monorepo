"""从节点配置和历史根重建分支执行配置。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal

from ghrah.ability.records import ToolRef
from ghrah.agents.model_options import ModelOptions
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_nodes import ActionNodes
from ghrah.validation import identifier, text_value
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

_FORMAT_VERSION = 2
type ToolMode = Literal["inherit", "override", "text_only"]


class BranchBinding(BaseModel):
    """模型工具名和该工具对应的成员版本。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: StrictStr
    ref: ToolRef
    binding_id: StrictStr | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("name")
    @classmethod
    def valid_name(cls, name: str) -> str:
        """核对可持久绑定的工具名。"""
        identifier(name, "工具绑定名")
        return name


class BranchToolChoice(BaseModel):
    """选择一个获授权的受管工具，可指定或复用 Agent 工具名。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    ref: ToolRef
    name: StrictStr | None = None
    binding_id: StrictStr | None = Field(default=None, exclude_if=lambda value: value is None)


class BranchConfiguration(BaseModel):
    """一次配置提交采用的模型、能力和轮次参数。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    model_endpoint: StrictStr | None
    system_prompt: StrictStr
    max_iterations: StrictInt = Field(ge=-1, le=2**63 - 1)
    communication_timeout: float = Field(strict=True, ge=-1, allow_inf_nan=False)
    abilities: tuple[ToolRef, ...]
    bindings: tuple[BranchBinding, ...]
    tool_mode: ToolMode = "override"
    model_options: ModelOptions = Field(
        default_factory=ModelOptions, exclude_if=lambda options: not options.model_fields_set
    )

    @field_validator("model_endpoint")
    @classmethod
    def valid_endpoint(cls, endpoint: str | None) -> str | None:
        """核对模型端点引用。"""
        if endpoint is not None:
            text_value(endpoint, "模型端点", max_length=256)
        return endpoint

    @field_validator("system_prompt")
    @classmethod
    def valid_prompt(cls, prompt: str) -> str:
        """校验提示词长度和编码。"""
        text_value(prompt, "系统提示词", max_length=65536, allow_blank=True)
        return prompt

    @field_validator("abilities")
    @classmethod
    def valid_abilities(cls, abilities: tuple[ToolRef, ...]) -> tuple[ToolRef, ...]:
        """一个成员版本在配置中只出现一次。"""
        if len(set(abilities)) != len(abilities):
            raise ValueError("能力引用重复")
        return abilities

    @field_validator("bindings")
    @classmethod
    def valid_bindings(cls, bindings: tuple[BranchBinding, ...]) -> tuple[BranchBinding, ...]:
        """工具表中的每个名字都有唯一绑定。"""
        if len({binding.name for binding in bindings}) != len(bindings):
            raise ValueError("工具绑定名重复")
        return bindings


type ConfigurationOrigin = Literal["default", "migration", "node"]


@dataclass(frozen=True, slots=True)
class ConfigurationSnapshot:
    """某个分支头的有效配置与可复核的来源。"""

    branch_id: str
    head_node_id: str
    source_node_id: str
    origin: ConfigurationOrigin
    configuration: BranchConfiguration

    def wire(self) -> dict:
        """返回分支配置管理面需要的字段。"""
        return {
            "branch_id": self.branch_id,
            "head_node_id": self.head_node_id,
            "source_node_id": self.source_node_id,
            "origin": self.origin,
            "format_version": _FORMAT_VERSION,
            "configuration": self.configuration.model_dump(mode="json"),
        }


class BranchConfigurations:
    """读取历史配置，并在调用者的提交事务里维护快照。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def at_node(self, branch_id: str, session_id: str, node_id: str) -> ConfigurationSnapshot:
        """沿指定节点的祖先取得最近的配置提交或历史根基线。"""
        lineage, params = ActionNodes(self._db).lineage(
            session_id, node_id, kinds=("configuration_changed",)
        )
        row = self._db.execute(
            lineage
            + """SELECT a.node_id AS source, 'node' AS origin, c.configuration
                 FROM ancestors a JOIN node_configurations c USING (node_id)
                 WHERE a.session_id = ? ORDER BY a.sequence DESC LIMIT 1""",
            (*params, session_id),
        ).fetchone()
        if row is None:
            row = self._db.execute(
                """SELECT n.node_id AS source, s.origin, s.configuration
                   FROM session_configuration_seeds s JOIN action_chain_nodes n USING (session_id)
                   WHERE s.session_id = ? AND n.kind = 'root'""",
                (session_id,),
            ).fetchone()
        if row is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "分支的历史配置不可用")
        return ConfigurationSnapshot(
            branch_id,
            node_id,
            row["source"],
            row["origin"],
            BranchConfiguration.model_validate_json(row["configuration"]),
        )

    def seed(self, session_id: str) -> BranchConfiguration:
        """读取尚未生成链起点时已持久固定的会话配置。"""
        row = self._db.execute(
            "SELECT configuration FROM session_configuration_seeds WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "会话初始配置不可用")
        return BranchConfiguration.model_validate_json(row[0])

    def current(
        self, branch_id: str, session_id: str, head_node_id: str, *, remember: bool = True
    ) -> ConfigurationSnapshot:
        """读当前分支头的快照，缺失或格式过期时按历史重建。"""
        row = self._db.execute(
            """SELECT source_node_id, origin, configuration FROM branch_configuration_snapshots
               WHERE branch_id = ? AND head_node_id = ? AND format_version = ?""",
            (branch_id, head_node_id, _FORMAT_VERSION),
        ).fetchone()
        if row is not None:
            return ConfigurationSnapshot(
                branch_id,
                head_node_id,
                row["source_node_id"],
                row["origin"],
                BranchConfiguration.model_validate_json(row["configuration"]),
            )
        snapshot = self.at_node(branch_id, session_id, head_node_id)
        if remember:
            self._remember(snapshot)
        return snapshot

    def record(
        self, branch_id: str, node_id: str, configuration: BranchConfiguration
    ) -> ConfigurationSnapshot:
        """在同一事务中固定配置节点的内容并更新分支快照。"""
        self._db.execute(
            "INSERT INTO node_configurations VALUES (?, ?)",
            (node_id, configuration.model_dump_json()),
        )
        snapshot = ConfigurationSnapshot(branch_id, node_id, node_id, "node", configuration)
        self._remember(snapshot)
        return snapshot

    def _remember(self, snapshot: ConfigurationSnapshot) -> None:
        if not self._db.in_transaction:
            raise RuntimeError("更新分支配置快照需要调用方事务")
        self._db.execute(
            """INSERT INTO branch_configuration_snapshots VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(branch_id) DO UPDATE SET head_node_id = excluded.head_node_id,
                 source_node_id = excluded.source_node_id, origin = excluded.origin,
                 format_version = excluded.format_version,
                 configuration = excluded.configuration""",
            (
                snapshot.branch_id,
                snapshot.head_node_id,
                snapshot.source_node_id,
                snapshot.origin,
                _FORMAT_VERSION,
                snapshot.configuration.model_dump_json(),
            ),
        )
