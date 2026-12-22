"""基于活动受管轮次提供授权发现和精确的技能读取。"""

from dataclasses import asdict
from typing import TYPE_CHECKING

from ghrah.legacy.ability.records import JsonValue, ToolRef, encode_tool_json
from ghrah.legacy.ability.requests import request_schema
from ghrah.legacy.ability.system_entries import (
    DESCRIBE_TOOL,
    LOAD_SKILL,
    SEARCH_SKILLS,
    SEARCH_TOOLS,
    SKILL_SEARCH,
    exact_ref,
)
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.errors import CoreError

if TYPE_CHECKING:
    from ghrah.legacy.ability.package.library import AbilityLibrary, MemberState
    from ghrah.legacy.core import Core


class Discovery:
    """从实时授权列出可见成员，沿领取快照标注当轮可调用范围。"""

    def __init__(self, core: Core, library: AbilityLibrary) -> None:
        self._core, self._library = core, library

    async def search_tools(self, run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        """分页列出授权的 Operation 摘要。"""
        return self._search(run, arguments, SEARCH_TOOLS, kind="operation")

    async def search_skills(
        self, run: AgentRun, arguments: dict[str, JsonValue], *, entry: ToolRef = SEARCH_SKILLS
    ) -> JsonValue:
        """分页列出授权的 Skill 摘要。"""
        return self._search(run, arguments, entry, kind="skill")

    async def describe_tool(self, run: AgentRun, arguments: dict[str, JsonValue]) -> JsonValue:
        """返回精确授予的 Operation 契约与实时装配状态。"""
        policy = self._policy(run, DESCRIBE_TOOL)
        ref = exact_ref(arguments.get("ref"))
        state = self._library.state(ref)
        if (
            state is None
            or not state.grantable
            or not state.has_tool_entry
            or not self._core.abilities.explain(run.agent_id, ref).allowed
        ):
            raise CoreError("ABILITY_DENIED", "目标成员不可发现")
        data = self._library.member(ref)["data"]
        if self._core.abilities.registry.request_kind(ref):
            data = {**data, "input_schema": request_schema(data["input_schema"])}
        return {
            **self._summary(ref, policy, data, state),
            **{
                key: data[key]
                for key in ("description", "input_schema", "output_schema", "effects")
            },
        }

    async def load_skill(
        self, run: AgentRun, arguments: dict[str, JsonValue], *, entry: ToolRef = LOAD_SKILL
    ) -> JsonValue:
        """读取当轮已固定且仍有授权的 Skill。"""
        policy = self._policy(run, entry)
        ref = exact_ref(arguments.get("ref"))
        if not any(
            target.ref == ref and target.effect == "skill" for target in policy.on_demand_targets
        ):
            raise CoreError("ABILITY_DENIED", "目标成员超出轮次授权范围")
        path = arguments.get("path")
        if path is not None and not isinstance(path, str):
            raise CoreError("INVALID_TOOL_ARGUMENTS", "技能路径必须是字符串")
        return self._library.skill(run.agent_id, ref, path)

    def _policy(self, run: AgentRun, entry: ToolRef) -> TurnToolPolicy:
        policy = self._core.active_tool_policy(run, entry)
        if policy is None:
            raise CoreError("ABILITY_DENIED", "发现入口需要有效的受管调用")
        return policy

    def _search(
        self, run: AgentRun, arguments: dict[str, JsonValue], entry: ToolRef, *, kind: str
    ) -> dict:
        policy = self._policy(run, entry)
        query, limit, cursor = (
            arguments.get("query", ""),
            arguments.get("limit", 10),
            arguments.get("cursor"),
        )
        if (
            not isinstance(query, str)
            or len(query) > 256
            or type(limit) is not int
            or not 1 <= limit <= 20
        ):
            raise CoreError("INVALID_TOOL_ARGUMENTS", "发现查询或页大小无效")
        search = query.strip().casefold()
        after = _key(exact_ref(cursor)) if cursor is not None else ("", "", "")
        items = []
        for ref in self._core.abilities.granted_members(run.agent_id):
            if _key(ref) <= after:
                continue
            state = self._library.state(ref)
            if (
                state is None
                or state.kind != kind
                or not state.grantable
                or (kind == "operation" and not state.has_tool_entry)
            ):
                continue
            data = self._library.member(ref)["data"]
            if (
                search
                and search
                not in " ".join((*_key(ref), data["title"], data["description"])).casefold()
            ):
                continue
            if len(items) == limit:
                return {"items": items, "next_cursor": items[-1]["ref"]}
            summary = self._summary(ref, policy, data, state)
            if entry == SKILL_SEARCH:
                summary["in_load_scope"] = any(
                    target.ref == ref and target.effect == "skill"
                    for target in policy.on_demand_targets
                )
            try:
                encode_tool_json({"items": [*items, summary], "next_cursor": summary["ref"]})
            except CoreError as exc:
                if exc.code != "TOOL_PAYLOAD_TOO_LARGE" or not items:
                    raise
                return {"items": items, "next_cursor": items[-1]["ref"]}
            items.append(summary)
        return {"items": items, "next_cursor": None}

    def _summary(
        self, ref: ToolRef, policy: TurnToolPolicy, data: dict, state: MemberState
    ) -> dict:
        result = {
            "ref": asdict(ref),
            "title": data["title"][:160],
            "description": data["description"][:240],
            "discoverable": True,
            "declarable": state.declarable,
            "executor_registered": state.managed_executor_registered,
            "available": state.available,
            "in_turn_scope": any(target.ref == ref for target in policy.on_demand_targets),
        }
        if state.kind == "skill":
            admitted = self._core.abilities.skill_scripts(ref)
            result["scripts"] = [
                target.script
                for target in policy.on_demand_targets
                if target.ref == ref and target.effect == "script" and target.script in admitted
            ][:20]
        return result


def _key(ref: ToolRef) -> tuple[str, str, str]:
    return ref.package, ref.version, ref.member
