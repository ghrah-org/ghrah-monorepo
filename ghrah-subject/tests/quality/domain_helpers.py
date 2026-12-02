# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查测试的共用夹具：造包、造检查项、造脚本化模型。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ghrah.chat.content import TextBlock, ToolCallBlock
from ghrah.chat.format import ChatFormat, LLMResponse

from ghrah.subject.quality.models import ItemStatus, Severity, StaticItem

__all__ = [
    "ScriptedLLM",
    "all_pass_items",
    "failing_item",
    "make_package",
    "submit_call",
]

_DEFAULT_BODY = """---
name: demo-guide
description: 在需要写演示说明时使用；不适用于生产部署。
metadata:
  title: Demo Guide
  tags: [demo]
---

# Demo Guide

按步骤写一份演示说明。
"""


def make_package(
    root: Path,
    *,
    namespace: str = "fixtures",
    name: str = "demo",
    version: str = "0.1.0",
    skill_key: str = "demo-guide",
    body: str = _DEFAULT_BODY,
    description: str | None = None,
    extra_skills: dict[str, str] | None = None,
    references: dict[str, str] | None = None,
    scripts: dict[str, str] | None = None,
    operation: bool = False,
    with_skills: bool = True,
) -> Path:
    """在 ``root`` 下造一个最小可用 ability 包。

    Args:
        root: 包根目录
        namespace: 身份命名空间
        name: 身份名
        version: 版本
        skill_key: 主 skill 成员键
        body: SKILL.md 正文
        description: 成员声明里的 description（默认从正文取一行）
        extra_skills: 额外的 skill 成员（键 → 正文）
        references: references 资源（键 → 相对 ``references/`` 的文件名）
        scripts: scripts 资源（键 → 脚本内容）
        operation: 是否额外声明一个 operation 成员
        with_skills: 是否生成 skill 成员（``False`` 用于造纯 operation 包）

    Returns:
        包根目录
    """

    root.mkdir(parents=True, exist_ok=True)
    skills: dict[str, Any] = {}
    members_all = {skill_key: body} if with_skills else {}
    members_all.update(extra_skills or {})

    for key, text in members_all.items():
        skill_dir = root / "skills" / key
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
        entry: dict[str, Any] = {
            "title": key,
            "description": description or f"{key} 的用途说明。",
            "body": {"path": f"skills/{key}/SKILL.md", "media_type": "text/markdown"},
            "assets": {},
            "references": {},
            "scripts": {},
        }
        if key == skill_key:
            for resource_key, filename in (references or {}).items():
                target = skill_dir / "references" / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("# 参考\n", encoding="utf-8", newline="\n")
                entry["references"][resource_key] = {
                    "path": f"skills/{key}/references/{filename}",
                    "media_type": "text/markdown",
                }
            for resource_key, content in (scripts or {}).items():
                target = skill_dir / "scripts" / f"{resource_key}.py"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
                entry["scripts"][resource_key] = {
                    "path": f"skills/{key}/scripts/{resource_key}.py",
                    "media_type": "text/x-python",
                }
        skills[key] = entry

    operations: dict[str, Any] = {}
    if operation:
        (root / "operations").mkdir(parents=True, exist_ok=True)
        (root / "operations" / "render.py").write_text(
            "def run() -> str:\n    return 'ok'\n", encoding="utf-8", newline="\n"
        )
        operations["render"] = {
            "title": "Render",
            "description": "渲染。",
            "entry": "operations/render.py",
            "input_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
            "output_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
        }

    definition = {
        "format": "ghrah.ability-definition",
        "schema_version": "1",
        "identity": {"namespace": namespace, "name": name, "version": version},
        "title": name,
        "description": f"{name} 包。",
        "members": {"operations": operations, "skills": skills},
    }
    (root / "ability.yaml").write_text(
        json.dumps(definition, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return root


def all_pass_items(*, location: str = "skills/demo-guide/SKILL.md:1") -> list[StaticItem]:
    """六项全 pass 的检查项。"""

    specs = [
        ("S1", "声明与正文一致", Severity.HIGH),
        ("S2", "description 三要素", Severity.HIGH),
        ("S3", "资源引用完整（双向）", Severity.HIGH),
        ("S4", "脚本可加载", Severity.HIGH),
        ("S6", "安全", Severity.HIGH),
        ("S7", "自一致性", Severity.WARN),
    ]
    return [
        StaticItem(
            id=check_id,
            name=name,
            severity=severity,
            status=ItemStatus.PASS,
            detail="检查通过",
            location=location,
        )
        for check_id, name, severity in specs
    ]


def failing_item(
    check_id: str = "S1",
    *,
    severity: Severity = Severity.HIGH,
    status: ItemStatus = ItemStatus.FAIL,
    detail: str = "发现不一致",
    location: str = "skills/demo-guide/SKILL.md:3",
    suggestion: str = "补齐缺失字段并同步 ability.yaml",
) -> StaticItem:
    """造一条失败项（带修复建议）。"""

    return StaticItem(
        id=check_id,
        name=check_id,
        severity=severity,
        status=status,
        detail=detail,
        location=location,
        suggestion=suggestion,
    )


def submit_call(items: list[StaticItem], *, call_id: str = "call-submit") -> LLMResponse:
    """造一次 ``submit_findings`` 的工具调用响应。"""

    payload = {
        "items": [
            {
                "id": item.id,
                "severity": str(item.severity),
                "status": str(item.status),
                "detail": item.detail,
                "location": item.location,
                "evidence": item.evidence,
                "suggestion": item.suggestion,
            }
            for item in items
        ]
    }
    return LLMResponse(
        content_blocks=[
            ToolCallBlock(id=call_id, name="submit_findings", arguments=payload),
        ]
    )


class ScriptedLLM(ChatFormat):
    """按剧本返回响应的假模型：验证 tool loop，不触碰网络。

    Args:
        responses: 依次返回的响应；用尽后返回纯文本（触发"未提交"失败）
    """

    def __init__(self, responses: list[LLMResponse]) -> None:
        super().__init__()
        self._responses = list(responses)
        self.seen_messages: list[list[Any]] = []
        self.seen_tools: list[dict[str, Any]] = []

    @property
    def model(self) -> str:
        """模型名（固定值）。"""

        return "scripted"

    def configure_tools(self, tools: list[dict[str, Any]]) -> None:
        """记录工具面，供断言。"""

        self.seen_tools = list(tools)
        super().configure_tools(tools)

    async def generate(
        self,
        messages: list[Any],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """返回下一段剧本。"""

        self.seen_messages.append(list(messages))
        if not self._responses:
            return LLMResponse(content_blocks=[TextBlock(text="我不确定。")])
        return self._responses.pop(0)
