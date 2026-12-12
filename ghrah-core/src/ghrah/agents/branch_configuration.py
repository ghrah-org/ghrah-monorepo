"""从节点配置和历史根重建分支执行配置。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal

from ghrah.ability.records import ToolRef
from ghrah.agents.model_options import ModelOptions
from ghrah.errors import CoreError
from ghrah.persistence.branch_configuration_schema import read_configuration, store_configuration
from ghrah.persistence.database import write_scope
from ghrah.validation import identifier, text_value
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator

_FORMAT_VERSION = 3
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
    defaults: tuple[BranchBinding, ...] = ()
    shared: bool = False

    def for_admission(self) -> BranchConfiguration:
        """在其他分支的基点上按已保存的默认绑定解析首次声明。"""
        config = self.configuration
        if not self.shared or config.tool_mode != "inherit":
            return config
        return config.model_copy(
            update={
                "tool_mode": "override",
                "bindings": self.defaults,
                "abilities": tuple(
                    dict.fromkeys((*config.abilities, *(b.ref for b in self.defaults)))
                ),
            }
        )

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

    def at_node(self, branch_id: str, agent_id: str, node_id: str) -> ConfigurationSnapshot:
        """直接读取节点引用的三份完整版本，不使用默认值补救缺失版本。"""
        source, kind, owner, data = read_configuration(self._db, agent_id, node_id)
        try:
            defaults = tuple(BranchBinding.model_validate(row) for row in data.pop("defaults"))
            config = BranchConfiguration.model_validate(data)
        except ValueError as exc:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "节点配置无效") from exc
        return ConfigurationSnapshot(
            branch_id,
            node_id,
            source,
            "default" if kind == "root" else "node",
            config,
            defaults,
            owner != branch_id,
        )

    def seed(self, agent_id: str) -> BranchConfiguration:
        """读取尚未生成链起点时已持久固定的 Agent 根配置。"""
        row = self._db.execute(
            "SELECT configuration FROM agent_configuration_seeds WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        if row is None:
            raise CoreError("BRANCH_CONFIGURATION_UNAVAILABLE", "Agent 根配置不可用")
        return BranchConfiguration.model_validate_json(row[0])

    def current(
        self, branch_id: str, agent_id: str, head_node_id: str, *, remember: bool = True
    ) -> ConfigurationSnapshot:
        """读当前分支头的快照，缺失或格式过期时按历史重建。"""
        snapshot = self.at_node(branch_id, agent_id, head_node_id)
        if (
            remember
            and not self._db.execute(
                """SELECT 1 FROM branch_configuration_snapshots WHERE branch_id=?
            AND head_node_id=? AND source_node_id=? AND origin=? AND format_version=?
            AND configuration=?""",
                (
                    branch_id,
                    head_node_id,
                    snapshot.source_node_id,
                    snapshot.origin,
                    _FORMAT_VERSION,
                    snapshot.configuration.model_dump_json(),
                ),
            ).fetchone()
        ):
            with write_scope(self._db):
                self._remember(snapshot)
        return snapshot

    def record(
        self, branch_id: str, node_id: str, configuration: BranchConfiguration
    ) -> ConfigurationSnapshot:
        """在同一事务中固定配置节点的内容并更新分支快照。"""
        store_configuration(self._db, node_id, configuration.model_dump(mode="json"))
        (agent_id,) = self._db.execute(
            "SELECT agent_id FROM agent_events WHERE node_id=?", (node_id,)
        ).fetchone()
        snapshot = self.at_node(branch_id, agent_id, node_id)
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
