# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""版本创建：复制、文件替换、版本递增与整树摘要。"""

from __future__ import annotations

from pathlib import Path

import pytest
from ghrah.ability.package.generate import BuildError

from ghrah.subject.evolution.core.release.versioning import bump_version, create_ability_version

SKILL = """---
name: demo-skill
description: Demo skill.
metadata:
  title: Demo
---

# Demo

- old
"""


def _package(tmp_path: Path) -> Path:
    root = tmp_path / "demo-pkg"
    (root / "skills" / "demo-skill").mkdir(parents=True)
    (root / "ability.yaml").write_text(
        "format: ghrah.ability-definition\n"
        "schema_version: '2'\n"
        "identity:\n"
        "  namespace: demo\n"
        "  name: pkg\n"
        "  version: 1.2.3\n"
        "title: Demo\n"
        "description: Demo package.\n"
        "members: []\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "skills" / "demo-skill" / "SKILL.md").write_text(SKILL, encoding="utf-8", newline="\n")
    return root


def test_bump_version() -> None:
    assert bump_version("1.2.3") == "1.2.4"
    assert bump_version("1.2.3", bump="minor") == "1.3.0"
    assert bump_version("1.2.3", bump="major") == "2.0.0"
    with pytest.raises(BuildError):
        bump_version("1.2.3", bump="bogus")
    with pytest.raises(BuildError):
        bump_version("1.2")


def test_create_candidate_applies_files_and_regenerates(tmp_path: Path) -> None:
    base = _package(tmp_path)
    candidate = tmp_path / "candidate"
    patched = SKILL.replace("- old", "- new")
    result = create_ability_version(
        base,
        candidate,
        file_updates={"skills/demo-skill/SKILL.md": patched},
    )
    assert result.version == "1.2.4"
    assert result.digest.startswith("sha256:")
    assert (candidate / "skills" / "demo-skill" / "SKILL.md").read_text(encoding="utf-8") == patched
    manifest = (candidate / "ability.yaml").read_text(encoding="utf-8")
    assert "version: 1.2.4" in manifest
    assert "member: demo.pkg.demo-skill" in manifest


def test_candidate_exists_is_rejected(tmp_path: Path) -> None:
    base = _package(tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    with pytest.raises(FileExistsError):
        create_ability_version(base, candidate)


def test_file_update_traversal_is_rejected(tmp_path: Path) -> None:
    base = _package(tmp_path)
    with pytest.raises(BuildError):
        create_ability_version(
            base,
            tmp_path / "candidate",
            file_updates={"../outside.md": "x"},
        )
    assert not (tmp_path / "candidate").exists()
