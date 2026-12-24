# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按 Ability 身份定位能力包目录的单元测试。

覆盖两条解析路径：用户安装根（``<root>/<namespace>/<name>/<version>``）与随包
分发的内置能力树（``ghrah.builtin_abilities/<dir>``），以及身份不一致、找不到时
的错误语义。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ghrah.builtin_abilities import BUILTIN_ROOT
from ghrah.subject.quality.errors import QualityRequestError
from ghrah.subject.quality.locate import locate_ability_package

from .quality_helpers import make_package


def test_locate_installed_package_with_explicit_version(tmp_path: Path) -> None:
    """安装根布局能按 ``namespace.name`` + 版本定位到包目录。"""

    root = tmp_path / "ability"
    package = make_package(root / "fixtures" / "demo" / "0.1.0")

    located = locate_ability_package("fixtures.demo", "0.1.0", ability_roots=(root,))

    assert located == package
    assert (located / "ability.yaml").is_file()


def test_locate_installed_package_without_version_picks_latest(tmp_path: Path) -> None:
    """``version=None`` 时取该身份下目录名最大的版本目录。"""

    root = tmp_path / "ability"
    make_package(root / "fixtures" / "demo" / "0.1.0")
    latest = make_package(root / "fixtures" / "demo" / "0.2.0", version="0.2.0")

    located = locate_ability_package("fixtures.demo", None, ability_roots=(root,))

    assert located == latest


def test_locate_builtin_package(tmp_path: Path) -> None:
    """内置树按目录名放、不带 namespace：未钉版本取最新，钉版本取对应目录。"""

    builtin = Path(str(BUILTIN_ROOT))

    located = locate_ability_package("ghrah.core", None)
    # 内置树同时带 0.1.0（core/）与 0.4.0（core_turn_actions/）；未指定版本取最新。
    assert located == builtin / "core_turn_actions"
    assert (located / "ability.yaml").is_file()

    pinned = locate_ability_package("ghrah.core", "0.1.0")
    assert pinned == builtin / "core"
    assert (pinned / "ability.yaml").is_file()


def test_identity_mismatch_is_rejected(tmp_path: Path) -> None:
    """目录存在但 ``ability.yaml`` 的 identity 与入参不一致 → 参数错误。"""

    root = tmp_path / "ability"
    make_package(root / "fixtures" / "demo" / "0.1.0", namespace="other")

    with pytest.raises(QualityRequestError, match="身份不匹配"):
        locate_ability_package("fixtures.demo", "0.1.0", ability_roots=(root,))


def test_unknown_ability_reports_searched_roots(tmp_path: Path) -> None:
    """找不到时错误消息带 ability / version 与搜索过的根。"""

    root = tmp_path / "ability"
    root.mkdir(parents=True)

    with pytest.raises(QualityRequestError) as info:
        locate_ability_package("fixtures.missing", "0.1.0", ability_roots=(root,))

    message = str(info.value)
    assert "fixtures.missing" in message
    assert "0.1.0" in message
    assert str(root) in message


def test_builtin_name_with_foreign_namespace_is_not_found() -> None:
    """内置树定位按 name，但 identity 的 namespace 必须匹配，否则视为不存在。"""

    with pytest.raises(QualityRequestError, match="找不到能力包"):
        locate_ability_package("other.core", None)


def test_builtin_version_mismatch_is_not_found() -> None:
    """内置包版本与请求版本不一致 → 找不到。"""

    with pytest.raises(QualityRequestError, match="找不到能力包"):
        locate_ability_package("ghrah.core", "9.9.9")


def test_invalid_ability_format_is_rejected() -> None:
    """``ability`` 只能是 ``name`` 或 ``namespace.name``，且不得含路径穿越段。"""

    with pytest.raises(QualityRequestError, match="name 或 namespace.name"):
        locate_ability_package("bad/name", None)

    with pytest.raises(QualityRequestError, match="路径段"):
        locate_ability_package("..", None)
