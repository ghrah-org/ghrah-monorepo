# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查测试的共用夹具：造最小可用 ability 包。

从 ``ghrah-core/tests/quality/quality_helpers.py`` 复制而来（测试工具不跨包
import）：subject 侧只用到 ``make_package``，用来在 ``tmp_path`` 下按安装根布局
``<root>/<namespace>/<name>/<version>/`` 造包。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["make_package"]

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
) -> Path:
    """在 ``root`` 下造一个最小可用 ability 包（单 skill 成员）。

    Args:
        root: 包根目录
        namespace: 身份命名空间
        name: 身份名
        version: 版本
        skill_key: 主 skill 成员键
        body: SKILL.md 正文
        description: 成员声明里的 description（默认按成员键生成）

    Returns:
        包根目录
    """

    root.mkdir(parents=True, exist_ok=True)
    skill_dir = root / "skills" / skill_key
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(body, encoding="utf-8", newline="\n")
    entry: dict[str, Any] = {
        "title": skill_key,
        "description": description or f"{skill_key} 的用途说明。",
        "body": {"path": f"skills/{skill_key}/SKILL.md", "media_type": "text/markdown"},
        "assets": {},
        "references": {},
        "scripts": {},
    }
    definition = {
        "format": "ghrah.ability-definition",
        "schema_version": "1",
        "identity": {"namespace": namespace, "name": name, "version": version},
        "title": name,
        "description": f"{name} 包。",
        "members": {"operations": {}, "skills": {skill_key: entry}},
    }
    (root / "ability.yaml").write_text(
        json.dumps(definition, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return root
