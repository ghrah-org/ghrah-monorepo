# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""按获授目录的精确名称读取完整 Skill 正文或已登记的相对文本附件。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from ghrah.ability.access import AccessError
from ghrah.ability.access.errors import SkillAccessError
from ghrah.ability.execution.base import Ability
from ghrah.ability.execution.execution_services import ABILITY_CONTENT
from ghrah.ability.local_content import SkillTextError, safe_skill_name
from ghrah.mcp.errors import McpError
from ghrah.types.results import ActionOutcome, ActionResult

if TYPE_CHECKING:
    from ghrah.ability.execution.execution_services import ExecutionServices
    from ghrah.ability.execution.hooks import Hook
    from ghrah.ability.execution.invocation import OperationCall

PERMISSIONS = {}
TITLE = "Load Skill"
SUMMARY = (
    "Load the complete text of a granted Skill by its exact alias/skill catalog name. "
    "Pass path to read a granted text attachment relative to that Skill. "
    "Content comes from the committed version; returned paths are package-relative."
)
TAGS = ["core", "skill"]
EFFECTS = []
TIMEOUT_MS = 60_000

__all__ = ["LoadSkillAbility", "LoadSkillInput"]


logger = logging.getLogger(__name__)

_FAILURE_MESSAGES = {
    "not_granted": "Skill or attachment not granted to this run",
    "version_changed": "Granted Skill version changed",
    "content_missing": "Granted Skill text unavailable",
    "invalid_text": "Granted content is not bounded UTF-8 text",
    "package_missing": "Granted Skill package version unavailable",
    "ambiguous_skill": "Multiple granted Skills match; use an exact alias/skill name",
    "invalid_request": "Invalid Skill name or relative attachment path",
    "service_unavailable": "Granted ability content service not wired",
    "mcp_activation_failed": "MCP activation failed; check trusted deployment configuration",
}


def _failure(
    full_name: str | None, reason: str, *, granted_skills: tuple[str, ...] = ()
) -> ActionResult:
    """工具结果和日志仅使用已过滤的标识与固定文案。"""
    name = full_name or "(unknown)"
    logger.warning("load_skill failed full_name=%s reason=%s", name, reason)
    data: dict[str, Any] = {
        "error": f"{name} ({reason}). {_FAILURE_MESSAGES[reason]}",
        "full_name": full_name,
        "reason": reason,
    }
    if granted_skills:
        data["granted_skills"] = list(granted_skills)
    return ActionResult(outcome=ActionOutcome.FAILURE, data=data)


class LoadSkillInput(BaseModel):
    """正文与附件共用获授 Skill 身份；path 不接受宿主文件路径。"""

    model_config = {"extra": "forbid"}

    full_name: str = Field(
        min_length=1,
        description=(
            "Exact alias/skill name from the available-skills catalog, a bare skill key "
            "when unambiguous, or the catalog entry's `read:` address (the committed "
            "SKILL.md path)."
        ),
    )
    path: str | None = Field(
        default=None,
        description=(
            "Optional registered attachment path relative to the Skill document, "
            "for example references/style.md. Omit to load the complete Skill document."
        ),
    )


Input = LoadSkillInput


class LoadSkillOutput(BaseModel):
    """LoadSkill 工具的成功结果契约。"""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(description="alias/skill that was loaded")
    instance_id: str = Field(description="Instance that owns the committed text")
    version_digest: str = Field(description="Committed version digest")
    member: str = Field(description="Member address of the document or attachment")
    path: str = Field(description="Package-relative path")
    media_type: str = Field(description="Media type")
    digest: str = Field(description="Content digest")
    total_bytes: int = Field(description="Total size in bytes")
    alias: str = Field(description="Package alias")
    uri: str = Field(description="ability: alias/member URI")
    content: str = Field(description="UTF-8 text")


Output = LoadSkillOutput  # v1 生成器入口别名（生成器只读 module.Output）


class LoadSkillAbility(Ability):
    """只读消费获授快照；成功结果经原工具结果通路进入 Context。"""

    @property
    def name(self) -> str:
        return "load_skill"

    def bind_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": SUMMARY,
                "parameters": LoadSkillInput.model_json_schema(),
            },
        }

    def to_prompt_description(self) -> str:
        """返回工具的简短调用说明。"""
        return "load_skill(full_name, path=None): read a granted Skill or text attachment"

    def get_hooks(self) -> list[Hook]:
        return []

    async def execute(self, call: OperationCall, services: ExecutionServices) -> ActionResult:
        full_name = safe_skill_name(call.arguments.get("full_name"))
        provider = services.get(ABILITY_CONTENT)
        if provider is None:
            return _failure(full_name, "service_unavailable")
        try:
            provider.validate_call(call)
        except AccessError:
            return _failure(full_name, "not_granted")
        try:
            request = LoadSkillInput.model_validate(call.arguments)
            result = await provider.load_skill(request.full_name, path=request.path)
        except AccessError as exc:
            names: tuple[str, ...] = ()
            if isinstance(exc, SkillAccessError):
                # 确定别名来自作用域内授予，格式仍在输出边界校验。
                full_name = safe_skill_name(exc.full_name) or full_name
                names = exc.granted_skills
            reason = exc.reason if exc.reason in _FAILURE_MESSAGES else "not_granted"
            if reason == "not_granted" and not names:
                try:
                    names = await provider.granted_skill_names()
                except AccessError:
                    pass
            names = tuple(name for value in names if (name := safe_skill_name(value)) is not None)
            return _failure(full_name, reason, granted_skills=names)
        except SkillTextError:
            return _failure(full_name, "invalid_text")
        except ValueError:
            return _failure(full_name, "invalid_request")
        except McpError:
            return _failure(full_name, "mcp_activation_failed")
        return ActionResult(outcome=ActionOutcome.SUCCESS, data=result)
