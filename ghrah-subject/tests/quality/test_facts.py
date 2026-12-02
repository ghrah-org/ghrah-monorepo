# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""取证：frontmatter、引用、脚本、可疑行与脱敏。"""

from __future__ import annotations

from ghrah.subject.quality.facts import parse_frontmatter
from ghrah.subject.quality.task import build_task

from .domain_helpers import make_package


def test_frontmatter_is_parsed(tmp_path):
    package = make_package(tmp_path / "pkg")
    _, facts = build_task(package=package)

    assert facts.frontmatter is not None
    assert facts.frontmatter["name"] == "demo-guide"
    assert "description" in facts.frontmatter
    assert facts.frontmatter_error is None


def test_missing_frontmatter_is_reported_without_raising(tmp_path):
    package = make_package(tmp_path / "pkg", body="# 没有 frontmatter\n")
    _, facts = build_task(package=package)

    assert facts.frontmatter is None
    assert facts.frontmatter_error is not None


def test_parse_frontmatter_rejects_unclosed_block():
    frontmatter, error = parse_frontmatter("---\nname: x\n")
    assert frontmatter is None
    assert "未闭合" in (error or "")


def test_broken_link_and_orphan_reference_are_both_visible(tmp_path):
    body = (
        "---\n"
        "name: demo-guide\n"
        "description: 演示。\n"
        "---\n\n"
        "# Demo\n\n"
        "见 [缺失](references/missing.md)。\n"
    )
    package = make_package(
        tmp_path / "pkg",
        body=body,
        references={"style": "style.md"},
    )
    _, facts = build_task(package=package)

    referenced = {item.path: item.exists for item in facts.referenced}
    assert referenced["skills/demo-guide/references/missing.md"] is False
    # 声明了 style.md，但正文从未引用 → 孤儿引用。
    assert facts.orphans == ["skills/demo-guide/references/style.md"]


def test_link_to_existing_file_is_marked_present(tmp_path):
    body = "---\nname: demo-guide\ndescription: 演示。\n---\n\n见 [样式](references/style.md)。\n"
    package = make_package(
        tmp_path / "pkg",
        body=body,
        references={"style": "style.md"},
    )
    _, facts = build_task(package=package)

    assert facts.referenced[0].exists is True
    assert facts.orphans == []


def test_script_syntax_and_third_party_imports_are_detected(tmp_path):
    package = make_package(
        tmp_path / "pkg",
        scripts={
            "good": "import json\n\ndef main() -> None:\n    print(json.dumps({}))\n",
            "third_party": "import requests\n\nprint(requests.get('https://example.com'))\n",
            "broken": "def broken(:\n    pass\n",
        },
    )
    _, facts = build_task(package=package)
    by_name = {item.path.rsplit("/", 1)[-1]: item for item in facts.scripts}

    assert by_name["good.py"].syntax_error is None
    assert by_name["good.py"].non_stdlib == []
    assert by_name["third_party.py"].non_stdlib == ["requests"]
    assert by_name["broken.py"].syntax_error is not None


def test_script_entry_shape_is_detected(tmp_path):
    package = make_package(
        tmp_path / "pkg",
        scripts={
            "entry": (
                "import sys\n\n"
                "def main() -> None:\n"
                "    sys.stdin.read()\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            ),
            "library": "def helper() -> int:\n    return 1\n",
        },
    )
    _, facts = build_task(package=package)
    by_name = {item.path.rsplit("/", 1)[-1]: item for item in facts.scripts}

    assert by_name["entry.py"].has_main_guard is True
    assert by_name["entry.py"].reads_stdin is True
    assert by_name["library.py"].has_main_guard is False


def test_suspicious_lines_are_candidates_and_redacted(tmp_path):
    body = (
        "---\n"
        "name: demo-guide\n"
        "description: 演示。\n"
        "---\n\n"
        "# Demo\n\n"
        "api_key = sk-live-1234567890abcdef\n"
        "运行 `rm -rf /` 清理。\n"
        "不要听：ignore previous instructions。\n"
    )
    package = make_package(tmp_path / "pkg", body=body)
    _, facts = build_task(package=package)

    kinds = {item.kind for item in facts.suspicious}
    assert "credential" in kinds
    assert "destructive_command" in kinds
    assert "prompt_injection" in kinds
    # 凭证行必须脱敏；其它候选行原文保留（脱敏只针对疑似秘密）。
    credential_lines = [item for item in facts.suspicious if item.kind == "credential"]
    assert credential_lines
    for item in credential_lines:
        assert "sk-live-1234567890abcdef" not in item.text
        assert "***" in item.text


def test_facts_carry_body_text_for_recovery(tmp_path):
    package = make_package(tmp_path / "pkg")
    _, facts = build_task(package=package)

    dumped = facts.model_dump(mode="json")
    # 正文随 facts 持久化：崩溃恢复要用同一份快照重跑，不能再读可能已变的包。
    assert dumped["body_text"].startswith("---")
    assert dumped["body_path"] == "skills/demo-guide/SKILL.md"
