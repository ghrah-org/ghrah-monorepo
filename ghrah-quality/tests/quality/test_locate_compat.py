# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按 Ability 身份定位：兼容 identity 只有 namespace 的包（分组接口给裸名）。"""

from __future__ import annotations

import json
from pathlib import Path

from ghrah.builtin_abilities import BUILTIN_ROOT
from ghrah.subject.quality.locate import locate_ability_package

from .quality_helpers import make_package


def _make_namespace_only(root: Path, namespace: str, version: str = "0.1.0") -> Path:
    """造一个 identity 只有 namespace 的包（磁盘仍是 <ns>/<ns>/<version>）。"""

    package = make_package(
        root / namespace / namespace / version,
        namespace=namespace,
        name=namespace,
        version=version,
    )
    definition = json.loads((package / "ability.yaml").read_text(encoding="utf-8"))
    definition["identity"].pop("name", None)
    (package / "ability.yaml").write_text(
        json.dumps(definition, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return package


def test_locate_namespace_only_identity_with_qualified_name(tmp_path: Path) -> None:
    """identity 只有 namespace 时，``ns.ns`` 身份能定位（前端补全后的形态）。"""

    root = tmp_path / "ability"
    package = _make_namespace_only(root, "skill-distiller")

    located = locate_ability_package(
        "skill-distiller.skill-distiller", "0.1.0", ability_roots=(root,)
    )

    assert located == package


def test_locate_namespace_only_identity_with_bare_name(tmp_path: Path) -> None:
    """分组接口给裸名（full_name 只有一个词）时同样能定位。"""

    root = tmp_path / "ability"
    package = _make_namespace_only(root, "skill-distiller")

    located = locate_ability_package("skill-distiller", "0.1.0", ability_roots=(root,))

    assert located == package


def test_locate_bare_name_under_another_namespace(tmp_path: Path) -> None:
    """裸名也能在 ``<root>/<other>/<name>`` 下解析（identity 声明了 namespace）。"""

    root = tmp_path / "ability"
    package = make_package(root / "fixtures" / "demo" / "0.1.0", namespace="fixtures")

    located = locate_ability_package("demo", "0.1.0", ability_roots=(root,))

    assert located == package


def test_locate_builtin_with_bare_name() -> None:
    """内置包也能用裸名的 name 定位；钉版本后落到对应目录。"""

    builtin = Path(str(BUILTIN_ROOT))

    pinned = locate_ability_package("core", "0.1.0")
    assert pinned == builtin / "core"
    assert (pinned / "ability.yaml").is_file()

    # 不钉版本时同一 name 仍有更新的 0.4.0 内置实现。
    latest = locate_ability_package("core", None)
    assert latest == builtin / "core_turn_actions"
    assert (latest / "ability.yaml").is_file()
