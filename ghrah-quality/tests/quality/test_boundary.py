# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查的依赖边界：实现归 Subject，Core 只提供 Ability 查询库。"""

from __future__ import annotations

import re
from pathlib import Path

_QUALITY_DIR = Path(__file__).resolve().parents[2] / "src" / "ghrah" / "subject" / "quality"

#: 允许从 ghrah-core 使用的库：Ability 包查询/解析，以及既有 Agent/LLM 基础设施。
_ALLOWED_CORE_LIBS = ("ghrah.ability.", "ghrah.chat.", "ghrah.llm.", "ghrah.types.")

_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+(ghrah\.[A-Za-z0-9_.]+)", re.MULTILINE)


def _imports() -> set[str]:
    found: set[str] = set()
    for path in _QUALITY_DIR.rglob("*.py"):
        found.update(_IMPORT_RE.findall(path.read_text(encoding="utf-8")))
    return found


def test_quality_never_calls_core_capability_layer() -> None:
    leaked = sorted(module for module in _imports() if module.startswith("ghrah.core"))
    assert leaked == [], f"质量检查不得直接调用 Core 能力层：{leaked}"


def test_core_library_use_is_limited_to_ability_and_agent_infra() -> None:
    core_libs = sorted(
        module
        for module in _imports()
        if module.startswith("ghrah.")
        and not module.startswith("ghrah.subject.")
        and module.split(".")[1] in {"ability", "chat", "llm", "types", "core"}
    )
    unexpected = [module for module in core_libs if not module.startswith(_ALLOWED_CORE_LIBS)]
    assert unexpected == [], f"出现未登记的 Core 依赖：{unexpected}"


def test_quality_is_implemented_under_subject() -> None:
    import ghrah.subject.quality as quality

    assert quality.__name__ == "ghrah.subject.quality"
