"""Agent 的持久身份、配置、会话与受信运行回执。"""

import json
import re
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
from ghrah.agents.model_options import ModelOptions
from ghrah.agents.retirement import require_live_agent, retire
from ghrah.errors import CoreError
from ghrah.persistence.action_chain_schema import ensure_main_root
from ghrah.persistence.database import transaction
from ghrah.validation import identifier, text_value

_ROOM_SESSION = re.compile(r"room/([0-9a-f]{32})/([0-9a-f]{32})")


AGENT_VIEW = """
SELECT a.*, r.instance_id
FROM agents a LEFT JOIN agent_runs r ON a.agent_id = r.agent_id AND r.active = 1
"""


@dataclass(frozen=True, slots=True)
class AgentTemplate:
    """宿主允许用来创建 Agent 的配置模板。"""

    template_id: str
    model_endpoint: str | None = None
    system_prompt: str = ""

    def __post_init__(self) -> None:
        identifier(self.template_id, "模板标识")
        _validate_config(self.model_endpoint, self.system_prompt)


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


def _agent_record(row: sqlite3.Row) -> AgentRecord:
    return AgentRecord(**{**dict(row), "model_options": json.loads(row["model_options"])})


@dataclass(frozen=True, slots=True)
class AgentSession:
    """归属单个 Agent 的持久会话。"""

    agent_id: str
    session_id: str
    name: str

    @property
    def room_scope(self) -> tuple[str, str] | None:
        """识别 Project Room 绑定使用的持久会话名称。"""
        match = _ROOM_SESSION.fullmatch(self.name)
        return (match[1], match[2]) if match else None


@dataclass(frozen=True, slots=True)
class AgentRun:
    """由受信宿主提交的运行实例归属。"""

    agent_id: str
    instance_id: str


@dataclass(frozen=True, slots=True)
class ProjectAgentSource:
    """创建回执使用的稳定身份和不可变模板参数。"""

    project_id: str
    request_id: str
    fingerprint: str
    template_revision: int
    max_iterations: int
    communication_timeout: float


def _room_session_name(project_id: str, room_id: str) -> str:
    name = f"room/{project_id}/{room_id}"
    if _ROOM_SESSION.fullmatch(name) is None:
        raise CoreError("INVALID_ARGUMENT", "Project 或 Room 标识无效")
    return name


def _validate_config(model_endpoint: str | None, system_prompt: str) -> None:
    if model_endpoint is not None:
        text_value(model_endpoint, "模型端点", max_length=256)
    text_value(system_prompt, "系统提示词", max_length=65536, allow_blank=True)


def require_agent(db: sqlite3.Connection, agent_id: str) -> None:
    """确认 Agent 存在，供各域共用同一个身份目录。"""
    if db.execute("SELECT 1 FROM agents WHERE agent_id = ?", (agent_id,)).fetchone() is None:
        raise CoreError("AGENT_NOT_FOUND", "Agent 不存在")


def require_session(db: sqlite3.Connection, agent_id: str, session_id: str) -> None:
    """确认会话在指定 Agent 下存在。"""
    if (
        db.execute(
            "SELECT 1 FROM sessions WHERE agent_id = ? AND session_id = ?", (agent_id, session_id)
        ).fetchone()
        is None
    ):
        raise CoreError("SESSION_NOT_FOUND", "Agent 的会话不存在")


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
    with transaction(db):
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
        """从受信模板创建稳定身份及默认会话。"""
        text_value(name, "Agent 名称", max_length=128)
        identifier(template_id, "模板标识")
        template = self._templates.get(template_id)
        if template is None:
            raise CoreError("TEMPLATE_NOT_FOUND", "Agent 模板不存在")
        with transaction(self._db) as db:
            agent_id = self._insert(db, name, template)
            self.create_session(agent_id, "default")
        return self.get(agent_id)

    def _insert(self, db: sqlite3.Connection, name: str, template: AgentTemplate) -> str:
        agent_id = uuid4().hex
        cursor = db.execute(
            """
            INSERT INTO agents (agent_id, name, template_id, model_endpoint, system_prompt)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO NOTHING
            """,
            (agent_id, name, template.template_id, template.model_endpoint, template.system_prompt),
        )
        if cursor.rowcount != 1:
            raise CoreError("AGENT_NAME_CONFLICT", "Agent 名称已存在")
        return agent_id

    def create_project_agent(
        self,
        source: ProjectAgentSource,
        template: AgentTemplate,
        members: Callable[[], Iterable[tuple[str, str, str]]],
        *,
        bind_defaults: Callable[[str], None] | None = None,
        legacy_fingerprint: str | None = None,
    ) -> tuple[str, bool]:
        """一次提交身份、会话、精确授权、默认绑定和创建回执。"""
        with transaction(self._db) as db:
            old = db.execute(
                "SELECT agent_id, fingerprint FROM project_agent_sources WHERE request_id = ?",
                (source.request_id,),
            ).fetchone()
            if old is not None:
                if old["fingerprint"] not in (source.fingerprint, legacy_fingerprint):
                    raise CoreError("IDEMPOTENCY_CONFLICT", "创建编号已用于不同 Agent 输入")
                return old["agent_id"], False
            refs = tuple(members())
            agent_id = self._insert(db, f"project-agent-{source.request_id}", template)
            db.executemany(
                """
                INSERT INTO ability_grants (agent_id, package, version, member, source, allowed)
                VALUES (?, ?, ?, ?, 'template', 1)
                """,
                ((agent_id, *ref) for ref in refs),
            )
            db.execute(
                "INSERT INTO project_agent_sources VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    agent_id,
                    source.project_id,
                    source.request_id,
                    source.fingerprint,
                    source.template_revision,
                    source.max_iterations,
                    source.communication_timeout,
                ),
            )
            if bind_defaults is not None:
                bind_defaults(agent_id)
            self.create_session(agent_id, "default")
        return agent_id, True

    def project_agent(self, project_id: str, agent_id: str) -> dict:
        """核对运行或配置请求的项目归属，并返回模板来源。"""
        row = self._db.execute(
            """
            SELECT template_revision, max_iterations, communication_timeout
            FROM project_agent_sources WHERE project_id = ? AND agent_id = ?
            """,
            (project_id, agent_id),
        ).fetchone()
        if row is None:
            raise CoreError("AGENT_NOT_FOUND", "该 Project 下没有此 Agent")
        return dict(row)

    def source_project(self, agent_id: str) -> str:
        """从 Core 已记录的来源读取 Agent 所属项目。"""
        row = self._db.execute(
            "SELECT project_id FROM project_agent_sources WHERE agent_id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            raise CoreError("AGENT_NOT_FOUND", "该 Agent 不属于受管 Project")
        return row["project_id"]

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
                AGENT_VIEW
                + " WHERE a.agent_id NOT IN (SELECT agent_id FROM retired_agents) ORDER BY a.name"
            )
        )

    def retire(self, project_id: str, agent_id: str, *, finish: bool) -> bool:
        """冻结 Project Agent 的工作入口或在离线后清理配置。"""
        return retire(self._db, project_id, agent_id, finish=finish)

    def update_config(
        self,
        agent_id: str,
        *,
        expected_revision: int,
        model_endpoint: str | None,
        system_prompt: str,
        model_options: dict | None = None,
    ) -> AgentRecord:
        """按已读取的修订更新模型引用和系统提示词。"""
        _validate_config(model_endpoint, system_prompt)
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
                              config_revision = config_revision + 1
            WHERE agent_id = ? AND config_revision = ?
        """,
            (model_endpoint, system_prompt, options, agent_id, expected_revision),
        )
        if cursor.rowcount != 1:
            raise CoreError("AGENT_CONFIG_CONFLICT", "Agent 配置修订已经变化")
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

    def create_session(self, agent_id: str, name: str) -> AgentSession:
        """为已有 Agent 创建独立的会话。"""
        text_value(name, "会话名称", max_length=128)
        require_agent(self._db, agent_id)
        require_live_agent(self._db, agent_id)
        session = AgentSession(agent_id, uuid4().hex, name)
        cursor = self._db.execute(
            """
            INSERT INTO sessions (agent_id, session_id, name) VALUES (?, ?, ?)
            ON CONFLICT(agent_id, name) DO NOTHING
        """,
            (session.agent_id, session.session_id, session.name),
        )
        if cursor.rowcount != 1:
            raise CoreError("SESSION_NAME_CONFLICT", "Agent 下已有同名会话")
        return session

    def default_session(self, agent_id: str) -> AgentSession:
        """定位 Agent 当前用于保存空根的兼容存储范围。"""
        return self._named_session(agent_id, "default")

    def room_session(self, project_id: str, agent_id: str, room_id: str) -> AgentSession:
        """读取 Core 已为该 Room 成员登记的存储范围。"""
        self.project_agent(project_id, agent_id)
        return self._named_session(agent_id, _room_session_name(project_id, room_id))

    def _named_session(self, agent_id: str, name: str) -> AgentSession:
        row = self._db.execute(
            "SELECT agent_id, session_id, name FROM sessions WHERE agent_id = ? AND name = ?",
            (agent_id, name),
        ).fetchone()
        if row is None:
            raise CoreError("SESSION_NOT_FOUND", "Agent 的会话不存在")
        return AgentSession(*row)

    def ensure_room_session(
        self, project_id: str, agent_id: str, room_id: str
    ) -> tuple[AgentSession, bool]:
        """建立 Room 的会话和初始主分支，重试返回同一个会话。"""
        name = _room_session_name(project_id, room_id)
        with transaction(self._db):
            self.project_agent(project_id, agent_id)
            existing = self._db.execute(
                "SELECT agent_id, session_id, name FROM sessions WHERE agent_id = ? AND name = ?",
                (agent_id, name),
            ).fetchone()
            if existing is not None:
                return AgentSession(*existing), False
            session = self.create_session(agent_id, name)
            ensure_main_root(self._db, session.session_id)
            return session, True

    def sessions(self, agent_id: str) -> tuple[AgentSession, ...]:
        """列出指定 Agent 的会话。"""
        require_agent(self._db, agent_id)
        return tuple(
            AgentSession(*row)
            for row in self._db.execute(
                "SELECT agent_id, session_id, name FROM sessions WHERE agent_id = ? ORDER BY name",
                (agent_id,),
            )
        )

    def session(self, agent_id: str, session_id: str) -> AgentSession:
        """读取指定 Agent 下的持久会话。"""
        row = self._db.execute(
            "SELECT agent_id, session_id, name FROM sessions WHERE agent_id = ? AND session_id = ?",
            (agent_id, session_id),
        ).fetchone()
        if row is None:
            raise CoreError("SESSION_NOT_FOUND", "Agent 的会话不存在")
        return AgentSession(*row)

    def session_page(self, agent_id: str, *, after: str, limit: int) -> tuple[AgentSession, ...]:
        """按稳定会话标识读取 Agent 会话目录的一页。"""
        return tuple(
            AgentSession(*row)
            for row in self._db.execute(
                """SELECT agent_id, session_id, name FROM sessions
                   WHERE agent_id = ? AND session_id > ? ORDER BY session_id LIMIT ?""",
                (agent_id, after, limit),
            )
        )

    def attach_run(self, agent_id: str, instance_id: str) -> AgentRun:
        """记录宿主已确认就绪的实例，并接受同一回执的重试。"""
        identifier(instance_id, "运行实例标识")
        with transaction(self._db) as db:
            agent = self.get(agent_id)
            require_live_agent(db, agent_id)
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

    def detach_run(self, run: AgentRun) -> None:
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
