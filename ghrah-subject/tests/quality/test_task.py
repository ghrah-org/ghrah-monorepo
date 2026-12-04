# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Q0 装配：成员选择、哈希、覆盖声明。"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import pytest

from ghrah.subject.quality.errors import QualityInputError
from ghrah.subject.quality.task import build_task

from .domain_helpers import make_package


def test_single_member_is_selected_automatically(tmp_path):
    package = make_package(tmp_path / "pkg")
    task, facts = build_task(package=package)

    assert task.target_skill == "demo-guide"
    assert task.ability.full_name == "fixtures.demo"
    assert task.ability.version == "0.1.0"
    assert task.ability.sha256.startswith("sha256:")
    assert len(task.ability.sha256) == len("sha256:") + 64
    assert task.skill.sha256.startswith("sha256:")
    assert task.skill.body == "skills/demo-guide/SKILL.md"
    assert task.members.skills == ["demo-guide"]
    assert task.members.operations == []
    assert task.coverage.skill == "implemented"
    assert task.coverage.operation == "reserved"
    assert task.reserved == ["S5"]
    assert facts.body_text.startswith("---")
    assert facts.frontmatter is not None


def test_package_digest_covers_whole_tree_not_only_member(tmp_path):
    package = make_package(tmp_path / "pkg")
    before, _ = build_task(package=package)

    extra = package / "notes.txt"
    extra.write_text("附加文件\n", encoding="utf-8", newline="\n")
    after, _ = build_task(package=package)

    assert before.ability.sha256 != after.ability.sha256
    # 成员内容没变，成员摘要不该变——两枚哈希各有用途，不能互相替代。
    assert before.skill.sha256 == after.skill.sha256


def test_multi_member_package_requires_explicit_skill(tmp_path):
    package = make_package(
        tmp_path / "pkg",
        extra_skills={"second-guide": "# second\n"},
    )
    with pytest.raises(QualityInputError, match="多个 skill"):
        build_task(package=package)

    task, _ = build_task(package=package, skill="second-guide")
    assert task.target_skill == "second-guide"
    assert task.members.skills == ["demo-guide", "second-guide"]


def test_unknown_skill_is_rejected(tmp_path):
    package = make_package(tmp_path / "pkg")
    with pytest.raises(QualityInputError, match="没有该 skill"):
        build_task(package=package, skill="nope")


def test_missing_definition_is_rejected(tmp_path):
    package = tmp_path / "empty"
    package.mkdir()
    with pytest.raises(QualityInputError, match="缺少 ability.yaml"):
        build_task(package=package)


def test_non_utf8_definition_is_rejected(tmp_path):
    package = make_package(tmp_path / "pkg")
    (package / "ability.yaml").write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(QualityInputError, match="UTF-8"):
        build_task(package=package)


def test_package_without_skills_is_rejected(tmp_path):
    package = make_package(tmp_path / "pkg", operation=True, with_skills=False)
    with pytest.raises(QualityInputError, match="没有 skill 成员"):
        build_task(package=package)


def test_operation_members_are_listed(tmp_path):
    package = make_package(tmp_path / "pkg", operation=True)
    task, _ = build_task(package=package)
    assert task.members.operations == ["render"]


def test_v2_definition_facts_are_populated():
    """schema v2（members 列表 + data 包装）也要取证到正文与成员声明。"""

    package = Path(str(resources.files("ghrah.ability.builtin"))) / "ability-builder"
    task, facts = build_task(package=package)

    assert task.skill.body == "skills/ability-package-development-guide/SKILL.md"
    assert facts.body_text
    assert facts.body_chars == len(facts.body_text)
    assert facts.declared["body"]["path"] == task.skill.body
    assert facts.notes == []
