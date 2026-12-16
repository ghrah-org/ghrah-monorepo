"""Project Agent 归属、模板快照和幂等创建进度。"""

import json
import sqlite3
from collections.abc import Sequence
from uuid import uuid4

from ghrah.ability.binding_policy import indexed_bindings
from ghrah.ability.records import ToolRef
from ghrah.ability.system_entries import SYSTEM_ENTRIES
from ghrah.errors import CoreError

from .projects import require_project
from .storage import SubjectError, Write, transaction
from .template_store import Templates
from .validation import PAGE_SIZE, page, page_args, request_key, resource_id, revision, text

_NEW_MEMBER_KEYS = {"namespace", "name", "member", "type", "version", "ability_type"}


def _legacy_member(item: dict) -> dict | None:
    """把旧能力引用或新模板成员引用映射为当前 Core 创建契约。"""
    if (
        not isinstance(item, dict)
        or "default_binding" in item
        and not isinstance(item["default_binding"], (str, type(None)))
    ):
        return None
    if _NEW_MEMBER_KEYS <= item.keys() <= _NEW_MEMBER_KEYS | {"default_binding"}:
        if item.get("ability_type") not in {"kernel", "external"}:
            return None
        version = item["version"]
        if version is not None and (not isinstance(version, str) or not version.strip()):
            return None
        package = f"{item['namespace']}.{item['name']}"
        full = item["member"]
        if not isinstance(full, str) or not full.startswith(package + "."):
            return None
        result = {
            "package": package,
            # 仅旧修订会保存内核成员 version=null；实际启动一直使用 0.1.0。
            "version": version if version is not None else "0.1.0",
            "member": full[len(package) + 1 :],
            "kind": item.get("type"),
        }
        if "default_binding" in item:
            result["default_binding"] = item["default_binding"]
        return result
    if item.keys() in (
        {"package", "version", "member", "kind"},
        {"package", "version", "member", "kind", "default_binding"},
    ):
        if not all(isinstance(item[key], str) for key in ("package", "version", "member", "kind")):
            return None
        if (
            item["kind"] not in {"operation", "skill", "mcp"}
            or not item["package"]
            or not item["version"]
            or not item["member"]
        ):
            return None
        return dict(item)
    return None


def _selected_members(template: list, request: Sequence[dict] | None) -> list[dict]:
    """按模板可用成员核对实例选择，生成 Core 的精确成员与别名。"""
    available: dict[tuple[str, str, str, str], dict] = {}
    for entry in template:
        legacy = _legacy_member(entry)
        if legacy is None:
            raise SubjectError("INVALID_ARGUMENT", "模板成员定义无效")
        default = legacy.pop("default_binding", None)
        key = legacy["package"], legacy["version"], legacy["member"], legacy["kind"]
        legacy["default_binding"] = (
            default
            if "default_binding" in entry
            else legacy["member"]
            if legacy["kind"] == "operation"
            else None
        )
        available[key] = legacy
    try:
        items = available.values() if request is None else tuple(request)
        choices = {}
        for raw in items:
            item = _legacy_member(raw)
            if item is None:
                raise SubjectError("INVALID_ARGUMENT", "能力成员引用无效")
            key = item["package"], item["version"], item["member"], item["kind"]
            source = available.get(key)
            if source is None:
                raise SubjectError("INVALID_ARGUMENT", "所选能力不属于该模板修订")
            if key in choices:
                raise SubjectError("INVALID_ARGUMENT", "能力成员不能重复")
            chosen = dict(source)
            if "default_binding" in item:
                chosen["default_binding"] = item["default_binding"]
            if chosen["default_binding"] is not None and chosen["kind"] == "skill":
                raise SubjectError("INVALID_ARGUMENT", "skill 成员不能设置默认工具名")
            if chosen["default_binding"] is not None:
                chosen["default_binding"] = text(chosen["default_binding"], 128)
                ref = ToolRef(item["package"], item["version"], item["member"])
                if ref in SYSTEM_ENTRIES:
                    if chosen["default_binding"] != item["member"]:
                        raise SubjectError("TOOL_UNAVAILABLE", "系统入口按有效授权自动声明")
                    chosen["default_binding"] = None
            choices[key] = chosen
        referenced = [
            (item["default_binding"], (item["package"], item["version"], item["member"]))
            for item in choices.values()
            if item["default_binding"] is not None
        ]
        indexed_bindings(tuple((name, ToolRef(*ref)) for name, ref in referenced))
        return [choices[key] for key in sorted(choices)]
    except SubjectError:
        raise
    except CoreError as exc:
        raise SubjectError(exc.code, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise SubjectError("INVALID_ARGUMENT", "能力成员引用无效") from exc


def _view(row: sqlite3.Row) -> dict:
    result = {**dict(row), "archived": bool(row["archived"])}
    if result.get("deletion_state") is None:
        result.pop("deletion_state", None)
    return result


class AgentStore:
    """只记录 Subject 持有的身份关系和展示信息。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db
        db.create_function("ghrah_casefold", 1, str.casefold, deterministic=True)
        self._templates = Templates(db)

    def get(self, *, project_id: str, agent_id: str) -> dict:
        """校验项目归属，读取本地记录。"""
        row = self._db.execute(
            """SELECT a.*, CASE d.finished WHEN 0 THEN 'deleting' WHEN 1 THEN 'deleted' END
                   AS deletion_state
               FROM project_agents a LEFT JOIN agent_deletions d USING (agent_id)
               WHERE a.project_id = ? AND a.agent_id = ?""",
            (resource_id(project_id), resource_id(agent_id)),
        ).fetchone()
        if row is None:
            raise SubjectError("NOT_FOUND", "该 Project 下没有此 Agent")
        return _view(row)

    def list(
        self,
        *,
        project_id: str,
        cursor: str | None = None,
        limit: int = PAGE_SIZE,
        include_archived: bool = False,
        archive_state: str | None = None,
        query: str = "",
    ) -> dict:
        """分页读取属于当前 Project 的 Agent。"""
        require_project(self._db, project_id)
        after, count = page_args(cursor, limit, include_archived)
        if archive_state not in (None, "active", "archived", "all"):
            raise SubjectError("INVALID_ARGUMENT", "归档筛选无效")
        archive = int(archive_state == "archived")
        all_states = archive_state == "all" or (archive_state is None and include_archived)
        needle = text(query, 320, empty=True).casefold()
        rows = self._db.execute(
            """SELECT * FROM project_agents WHERE project_id = :project AND agent_id > :after
            AND agent_id NOT IN (SELECT agent_id FROM agent_deletions WHERE finished = 1)
            AND (:all_states OR archived = :archive)
            AND (:needle = '' OR instr(ghrah_casefold(name), :needle)
                 OR instr(ghrah_casefold(description), :needle) OR instr(agent_id, :needle))
            ORDER BY agent_id LIMIT :count""",
            {
                "project": project_id,
                "after": after,
                "all_states": all_states,
                "archive": archive,
                "needle": needle,
                "count": count,
            },
        )
        return page([_view(row) for row in rows], limit, "agent_id")

    def writable(self, project: str, agent: str) -> dict:
        """核对 Project 和 Agent 均处于可编辑状态。"""
        require_project(self._db, project, writable=True)
        row = self.get(project_id=project, agent_id=agent)
        if row.get("deletion_state"):
            raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")
        if row["archived"]:
            raise SubjectError("AGENT_ARCHIVED", "请先恢复 Agent")
        return row

    def require_not_retired(self, agent_id: str) -> None:
        """允许独立 Workspace 使用，拒绝为历史身份重新配置或启动。"""
        if self._db.execute(
            "SELECT 1 FROM agent_deletions WHERE agent_id = ?", (agent_id,)
        ).fetchone():
            raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")

    def startup_policy(self, project: str, agent: str) -> str:
        """读取当前 Agent 归属所允许的项目开机恢复策略。"""
        self.writable(project, agent)
        return require_project(self._db, project)["on_restart"]

    def prepare(
        self,
        principal: str,
        request_id: str,
        project_id: str,
        template_id: str,
        template_revision: int,
        name: str,
        description: str,
        abilities: Sequence[dict] | None,
    ) -> tuple[dict, str | None]:
        """保存一次不可变创建输入，重试继续原有核心请求。"""
        key = principal, request_key(request_id)
        resource_id(project_id)
        resource_id(template_id)
        name, description = text(name, 160), text(description, 1600, empty=True)
        if (
            type(template_revision) is not int
            or not 0 < template_revision <= 2**53 - 1
            or (abilities is not None and (not isinstance(abilities, list) or len(abilities) > 300))
        ):
            raise SubjectError("INVALID_ARGUMENT", "请指定模板修订及明确选择的能力成员")
        with transaction(self._db):
            old = self._db.execute(
                "SELECT * FROM agent_creations WHERE principal = ? AND request_id = ?", key
            ).fetchone()
            if old is None or old["agent_id"] is None:
                require_project(self._db, project_id, writable=True)
            snapshot = self._templates.get(template_id=template_id, revision=template_revision)
            selected = _selected_members(snapshot["available_members"], abilities)
            identity = {
                "project_id": project_id,
                "template_id": template_id,
                "template_revision": template_revision,
                "name": name,
                "description": description,
                "abilities": selected,
            }
            serialized = json.dumps(identity, ensure_ascii=False, sort_keys=True)
            if old:
                if old["input"] != serialized:
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于不同创建参数")
                return json.loads(old["payload"]), old["agent_id"]
            if snapshot["archived_at"] is not None:
                raise SubjectError("TEMPLATE_ARCHIVED", "请先启用模板再创建 Agent")
            core_request = uuid4().hex
            # 项目展示名可重名、可修改，Core 内使用本次创建的稳定名称。
            payload = {
                "request_id": core_request,
                "name": f"agent-{core_request}",
                "model_endpoint": snapshot["model"]["endpoint_name"],
                "system_prompt": snapshot["prompt"]["system_prompt"],
                "max_iterations": snapshot["context_policy"]["max_iterations"],
                "communication_timeout": snapshot["context_policy"]["communication_timeout"],
                "abilities": selected,
            }
            self._db.execute(
                "INSERT INTO agent_creations VALUES (?, ?, ?, ?, ?, NULL)",
                (*key, serialized, payload["request_id"], json.dumps(payload, ensure_ascii=False)),
            )
            return payload, None

    def finish(self, core_request: str, agent_id: str) -> Write:
        """将 Core 的稳定回执与 Project 关系一同提交。"""
        with transaction(self._db):
            row = self._db.execute(
                "SELECT input, agent_id FROM agent_creations WHERE core_request_id = ?",
                (core_request,),
            ).fetchone()
            assert row is not None
            body = json.loads(row["input"])
            project_id = body["project_id"]
            if row["agent_id"] is not None:
                if row["agent_id"] != agent_id:
                    raise SubjectError("CREATION_PENDING", "Core 创建回执与已登记的 Agent 不一致")
                return Write(self.get(project_id=project_id, agent_id=agent_id), False)
            require_project(self._db, project_id, writable=True)
            self._db.execute(
                """
                INSERT INTO project_agents (
                    agent_id, project_id, template_id, template_revision, name, description
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    resource_id(agent_id),
                    project_id,
                    body["template_id"],
                    body["template_revision"],
                    body["name"],
                    body["description"],
                ),
            )
            self._db.execute(
                "UPDATE agent_creations SET agent_id = ? WHERE core_request_id = ?",
                (agent_id, core_request),
            )
            return Write(self.get(project_id=project_id, agent_id=agent_id), True)

    def update(
        self, *, project_id: str, agent_id: str, expected_revision: int, name: str, description: str
    ) -> Write:
        """条件写入 Project 展示字段。"""
        name, description = text(name, 160), text(description, 1600, empty=True)
        with transaction(self._db):
            old = self.writable(project_id, agent_id)
            revision(expected_revision, old["revision"])
            if (name, description) == (old["name"], old["description"]):
                return Write(old, False)
            self._db.execute(
                """UPDATE project_agents SET name = ?, description = ?, revision = revision + 1
                WHERE agent_id = ?""",
                (name, description, agent_id),
            )
            return Write(self.get(project_id=project_id, agent_id=agent_id), True)

    def archive(
        self, *, project_id: str, agent_id: str, expected_revision: int, archived: bool
    ) -> Write:
        """条件归档或恢复归属，保留身份和运行记录。"""
        if type(archived) is not bool:
            raise SubjectError("INVALID_ARGUMENT", "归档状态无效")
        with transaction(self._db):
            require_project(self._db, project_id, writable=True)
            old = self.get(project_id=project_id, agent_id=agent_id)
            if old.get("deletion_state"):
                raise SubjectError("AGENT_RETIRED", "Agent 已进入删除流程")
            revision(expected_revision, old["revision"])
            if old["archived"] == archived:
                return Write(old, False)
            self._db.execute(
                """UPDATE project_agents SET archived = ?, revision = revision + 1
                WHERE agent_id = ?""",
                (archived, agent_id),
            )
            return Write(self.get(project_id=project_id, agent_id=agent_id), True)
