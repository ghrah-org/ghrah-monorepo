"""Agent 的持久身份、配置与受信运行回执。"""

import json
import math
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from uuid import uuid4

from ghrah.agents.execution_policy import (
    SlotLimits,
    SlotPolicy,
    read_slot_policy,
    write_slot_policy,
)
from ghrah.agents.instance_store import sync_instance_config
from ghrah.agents.model_options import ModelOptions
from ghrah.agents.retirement import require_live_agent, retire
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_schema import ensure_main_root
from ghrah.persistence.branch_configuration_schema import seed_agent_configuration
from ghrah.persistence.database import transaction
from ghrah.validation import identifier, text_value

AGENT_VIEW = """
SELECT a.agent_id, COALESCE(c.name, a.name) AS name, a.template_id, a.model_endpoint,
       a.system_prompt, a.config_revision, a.model_options, a.max_iterations,
       a.communication_timeout, r.instance_id
FROM agents a LEFT JOIN agent_runs r ON a.agent_id = r.agent_id AND r.active = 1
LEFT JOIN agent_creations c ON c.agent_id = a.agent_id
"""


@dataclass(frozen=True, slots=True)
class AgentTemplate:
    """宿主允许用来创建 Agent 的配置模板。"""

    template_id: str
    model_endpoint: str | None = None
    system_prompt: str = ""
    max_iterations: int = -1
    communication_timeout: float = 300.0

    def __post_init__(self) -> None:
        identifier(self.template_id, "模板标识")
        _validate_config(self.model_endpoint, self.system_prompt)
        _validate_limits(self.max_iterations, self.communication_timeout)


@dataclass(frozen=True, slots=True)
class AgentRecord:
    """稳定身份及最近配置，运行状态取自当前实例回执。"""

    agent_id: str
    name: str
    template_id: str
    model_endpoint: str | None
    system_prompt: str
    config_revision: int
    instance_id: str | None
    model_options: dict[str, int | float | bool | str]
    max_iterations: int
    communication_timeout: float


def _agent_record(row: sqlite3.Row) -> AgentRecord:
    return AgentRecord(**{**dict(row), "model_options": json.loads(row["model_options"])})


@dataclass(frozen=True, slots=True)
class AgentRun:
    """由受信宿主提交的运行实例归属。"""

    agent_id: str
    instance_id: str


def _validate_limits(iterations: int, timeout: float) -> None:
    if (
        type(iterations) is not int
        or not -1 <= iterations <= 2**53 - 1
        or type(timeout) not in (float, int)
        or not -1 <= timeout <= 2**53 - 1
        or not math.isfinite(timeout)
    ):
        raise CoreError("INVALID_ARGUMENT", "迭代上限或通信超时无效")


def _validate_config(model_endpoint: str | None, system_prompt: str) -> None:
    if model_endpoint is not None:
        text_value(model_endpoint, "模型端点", max_length=256)
    text_value(system_prompt, "系统提示词", max_length=None, allow_blank=True)


def require_agent(db: sqlite3.Connection, agent_id: str) -> None:
    """确认 Agent 存在，供各域共用同一个身份目录。"""
    if db.execute("SELECT 1 FROM agents WHERE agent_id = ?", (agent_id,)).fetchone() is None:
        raise CoreError("AGENT_NOT_FOUND", "Agent 不存在")


def require_run(db: sqlite3.Connection, run: AgentRun) -> None:
    """确认一次运行仍有权代表它的 Agent。"""
    if (
        db.execute(
            "SELECT 1 FROM agent_runs WHERE agent_id = ? AND instance_id = ? AND active = 1",
            (run.agent_id, run.instance_id),
        ).fetchone()
        is None
    ):
        raise CoreError("STALE_AGENT_RUN", "Agent 运行实例已失效")


def _interrupted(db: sqlite3.Connection, instance_id: str | None = None) -> None:
    # 处理中投递都携带领取实例，退出后保留领取事实用于诊断。
    db.execute(
        """
        UPDATE deliveries SET state = 'interrupted', error = 'TURN_INTERRUPTED',
            finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        WHERE state = 'processing' AND (? IS NULL OR instance_id = ?)
    """,
        (instance_id, instance_id),
    )


def retire_runs(db: sqlite3.Connection) -> None:
    """当 Core 收回数据根时结清上一个持有者的运行事实。"""
    from ghrah.agents.execution_recovery import recover_executions

    with transaction(db):
        recover_executions(db)
        _interrupted(db)
        db.execute("UPDATE agent_runs SET active = 0 WHERE active = 1")


class AgentDirectory:
    """管理领域身份和实例回执，由宿主实际启动与停止进程。"""

    def __init__(self, db: sqlite3.Connection, templates: Iterable[AgentTemplate]) -> None:
        self._db = db
        self._templates: dict[str, AgentTemplate] = {}
        for template in templates:
            if template.template_id in self._templates:
                raise CoreError("TEMPLATE_CONFLICT", "Agent 模板标识重复")
            self._templates[template.template_id] = template

    def create(self, name: str, template_id: str) -> AgentRecord:
        """从受信模板创建稳定身份及根配置。"""
        text_value(name, "Agent 名称", max_length=128)
        identifier(template_id, "模板标识")
        template = self._templates.get(template_id)
        if template is None:
            raise CoreError("TEMPLATE_NOT_FOUND", "Agent 模板不存在")
        with transaction(self._db) as db:
            agent_id = self._insert(db, name, template)
            seed_agent_configuration(db, agent_id)
            ensure_main_root(db, agent_id)
        return self.get(agent_id)

    def _insert(
        self,
        db: sqlite3.Connection,
        name: str | None,
        template: AgentTemplate,
        model_options: ModelOptions = ModelOptions(),
    ) -> str:
        agent_id = uuid4().hex
        cursor = db.execute(
            """
            INSERT INTO agents (agent_id, name, template_id, model_endpoint, system_prompt,
                                max_iterations, communication_timeout, model_options)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(name) DO NOTHING
            """,
            (
                agent_id,
                name or f"agent-{agent_id}",
                template.template_id,
                template.model_endpoint,
                template.system_prompt,
                template.max_iterations,
                template.communication_timeout,
                model_options.model_dump_json(exclude_none=True),
            ),
        )
        if cursor.rowcount != 1:
            raise CoreError("AGENT_NAME_CONFLICT", "Agent 名称已存在")
        return agent_id

    def create_once(
        self,
        *,
        principal: str,
        request_id: str,
        fingerprint: str,
        name: str,
        template: AgentTemplate,
        validate_members: Callable[[], None] | None = None,
        model_options: ModelOptions = ModelOptions(),
        snapshot: Callable[[sqlite3.Connection, str, str], None] | None = None,
    ) -> tuple[str, bool]:
        """按可信调用者保存创建回执，重试不重复授予已撤销的能力。"""
        text_value(principal, "创建主体", max_length=1024)
        identifier(request_id, "创建编号")
        text_value(name, "Agent 名称", max_length=128)
        with transaction(self._db) as db:
            old = db.execute(
                "SELECT agent_id, fingerprint FROM agent_creations "
                "WHERE principal = ? AND request_id = ?",
                (principal, request_id),
            ).fetchone()
            if old is not None:
                if old["fingerprint"] != fingerprint:
                    raise CoreError("IDEMPOTENCY_CONFLICT", "创建编号已用于不同 Agent 输入")
                return old["agent_id"], False
            if validate_members is not None:
                validate_members()
            agent_id = self._insert(db, None, template, model_options)
            created = db.execute(
                """INSERT INTO agent_creations (agent_id, principal, request_id, fingerprint, name)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(principal, name) DO NOTHING""",
                (agent_id, principal, request_id, fingerprint, name),
            )
            if not created.rowcount:
                raise CoreError("AGENT_NAME_CONFLICT", "此调用者已有同名 Agent")
            if snapshot is not None:
                snapshot(db, agent_id, name)
            seed_agent_configuration(db, agent_id)
            ensure_main_root(db, agent_id)
        return agent_id, True

    def creation_receipt(self, principal: str, request_id: str) -> dict:
        """只读同一快照内本主体的创建回执和当前退役状态。"""
        text_value(principal, "创建主体", max_length=1024)
        identifier(request_id, "创建编号")
        row = self._db.execute(
            """SELECT c.agent_id, CASE r.finished WHEN 0 THEN 'retiring'
                   WHEN 1 THEN 'retired' ELSE 'live' END AS retirement_state
               FROM agent_creations c LEFT JOIN retired_agents r USING (agent_id)
               WHERE c.principal = ? AND c.request_id = ?""",
            (principal, request_id),
        ).fetchone()
        if row is None:
            return {"request_id": request_id, "state": "absent"}
        return {"request_id": request_id, "state": "committed", **dict(row)}

    def owner_of(self, agent_id: str) -> str:
        """从持久创建回执读取主体，未登记的 Agent 不参与通用宿主授权。"""
        identifier(agent_id, "Agent 标识")
        row = self._db.execute(
            "SELECT principal FROM agent_creations WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise CoreError("AGENT_NOT_FOUND", "没有可管理的 Agent")
        return row[0]

    def require_owner(self, principal: str, agent_id: str) -> None:
        """只有受理创建请求的原主体可通过通用入口管理该身份。"""
        if not principal or self.owner_of(agent_id) != principal:
            raise CoreError("AGENT_NOT_FOUND", "没有可管理的 Agent")

    def get(self, agent_id: str) -> AgentRecord:
        """读取指定 Agent 的配置和运行回执。"""
        row = self._db.execute(AGENT_VIEW + " WHERE a.agent_id = ?", (agent_id,)).fetchone()
        if row is None:
            raise CoreError("AGENT_NOT_FOUND", "Agent 不存在")
        return _agent_record(row)

    def list(self) -> tuple[AgentRecord, ...]:
        """按名称读取集群 Agent 目录。"""
        return tuple(
            _agent_record(row)
            for row in self._db.execute(
                AGENT_VIEW + " WHERE a.agent_id NOT IN (SELECT agent_id FROM retired_agents) "
                "ORDER BY COALESCE(c.name, a.name), a.agent_id"
            )
        )

    def retirement_state(self, agent_id: str) -> str:
        """区分可用身份、退役中的身份和只保留历史的身份。"""
        state = self._db.execute(
            "SELECT finished FROM retired_agents WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if state is None:
            return "live"
        return "retired" if state["finished"] else "retiring"

    def retire(self, agent_id: str, *, finish: bool) -> bool:
        """冻结 Agent 的工作入口或在离线后清理配置。"""
        if type(finish) is not bool:
            raise CoreError("INVALID_ARGUMENT", "退役阶段无效")
        return retire(self._db, agent_id, finish=finish)

    def update_config(
        self,
        agent_id: str,
        *,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
        model_options: dict | None = None,
        max_iterations: int | None = None,
        communication_timeout: float | None = None,
    ) -> AgentRecord:
        """按已读取的修订更新模型引用和系统提示词。"""
        _validate_config(model_endpoint, system_prompt)
        _validate_limits(
            -1 if max_iterations is None else max_iterations,
            300.0 if communication_timeout is None else communication_timeout,
        )
        options = (
            ModelOptions.validate_wire(model_options).model_dump_json(exclude_none=True)
            if model_options is not None
            else None
        )
        if type(expected_revision) is not int or not 0 <= expected_revision <= 2**63 - 1:
            raise CoreError("INVALID_ARGUMENT", "Agent 配置修订无效")
        require_agent(self._db, agent_id)
        require_live_agent(self._db, agent_id)
        cursor = self._db.execute(
            """
            UPDATE agents SET model_endpoint = ?, system_prompt = ?,
                              model_options = COALESCE(?, model_options),
                              max_iterations = COALESCE(?, max_iterations),
                              communication_timeout = COALESCE(?, communication_timeout),
                              config_revision = config_revision + 1
            WHERE agent_id = ? AND config_revision = ?
        """,
            (
                model_endpoint,
                system_prompt,
                options,
                max_iterations,
                communication_timeout,
                agent_id,
                expected_revision,
            ),
        )
        if cursor.rowcount != 1:
            raise CoreError("AGENT_CONFIG_CONFLICT", "Agent 配置修订已经变化")
        sync_instance_config(self._db, agent_id)
        return self.get(agent_id)

    def execution_policy(self, agent_id: str, limits: SlotLimits) -> SlotPolicy:
        """读取独立于模型配置的 Agent 执行额度。"""
        require_agent(self._db, agent_id)
        return read_slot_policy(self._db, agent_id, limits)

    def configure_execution(
        self,
        agent_id: str,
        *,
        configured_slots: int | None,
        expected_revision: int,
        limits: SlotLimits,
    ) -> tuple[SlotPolicy, bool]:
        """原子校验修订并保存 Agent 的并发覆盖值。"""
        with transaction(self._db) as db:
            require_agent(db, agent_id)
            require_live_agent(db, agent_id)
            return write_slot_policy(db, agent_id, configured_slots, expected_revision, limits)

    def attach_run(
        self, agent_id: str, instance_id: str, *, expected_revision: int | None = None
    ) -> AgentRun:
        """记录宿主已确认就绪的实例，并接受同一回执的重试。"""
        identifier(instance_id, "运行实例标识")
        with transaction(self._db) as db:
            agent = self.get(agent_id)
            require_live_agent(db, agent_id)
            if expected_revision is not None and (
                type(expected_revision) is not int or agent.config_revision != expected_revision
            ):
                raise CoreError("AGENT_CONFIG_CONFLICT", "Agent 启动期间模型配置已改变，请重试")
            if agent.instance_id == instance_id:
                return AgentRun(agent_id, instance_id)
            if agent.instance_id is not None:
                raise CoreError("AGENT_ALREADY_RUNNING", "Agent 已有运行实例")
            cursor = db.execute(
                """
                INSERT INTO agent_runs (instance_id, agent_id, active) VALUES (?, ?, 1)
                ON CONFLICT(instance_id) DO NOTHING
            """,
                (instance_id, agent_id),
            )
            if cursor.rowcount != 1:
                raise CoreError("STALE_AGENT_RUN", "运行实例标识已使用")
        return AgentRun(agent_id, instance_id)

    def detach_run(self, run: AgentRun) -> bool:
        """记录宿主确认的退出，中断该次运行尚未结算的投递。"""
        with transaction(self._db) as db:
            cursor = db.execute(
                """
                UPDATE agent_runs SET active = 0
                WHERE agent_id = ? AND instance_id = ? AND active = 1
            """,
                (run.agent_id, run.instance_id),
            )
            if cursor.rowcount == 1:
                _interrupted(db, run.instance_id)
            return cursor.rowcount == 1
