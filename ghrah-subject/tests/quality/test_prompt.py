# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""首条用户消息：正文单次注入、事实视图不含正文、提示词版本。"""

from __future__ import annotations

import json

from ghrah.subject.quality.engine.prompt import PROMPT_VERSION, build_user_message
from ghrah.subject.quality.task import build_task

from .domain_helpers import make_package

_BODY = """---
name: demo-guide
description: 演示用 description。
---

# Demo Guide

BODY-MARKER-UNIQUE 这一行用来确认正文只出现一次。
"""


def _message(tmp_path, *, body_limit: int = 32_000) -> tuple[str, dict]:
    package = make_package(tmp_path / "pkg", body=_BODY)
    task, facts = build_task(package=package)
    return build_user_message(task, facts, body_limit=body_limit), facts.prompt_view()


def test_prompt_version_is_bumped() -> None:
    assert PROMPT_VERSION == "qc-rubric-v3"


def test_body_is_injected_exactly_once(tmp_path) -> None:
    """正文只在「正文原文」段落出现一次；facts JSON 里不再重复。"""

    message, view = _message(tmp_path)

    assert message.count("BODY-MARKER-UNIQUE") == 1
    assert "body" not in view
    assert view["body_path"] == "skills/demo-guide/SKILL.md"
    assert view["body_sha256"].startswith("sha256:")
    # 标题行本身不应夹带正文（之前的 bug 会把整篇正文拼在标题后面）。
    heading = next(line for line in message.splitlines() if line.startswith("## 正文原文"))
    assert len(heading) < 120
    assert "不要再用 read_file 重复读取本文件" in message


def test_truncated_body_tells_model_to_read_the_rest(tmp_path) -> None:
    """超长正文按 body_limit 截断，并明确告知剩余部分才需要 read_file。"""

    message, view = _message(tmp_path, body_limit=40)

    assert "已截断" in message
    assert "read_file" in message
    assert view["body_chars"] > 40
    # 截断后的正文块只有前 40 字符，标记行在正文后部，不应出现。
    assert "BODY-MARKER-UNIQUE" not in message


def test_facts_json_has_no_body_copy(tmp_path) -> None:
    message, _ = _message(tmp_path)
    start = message.index("```json")
    end = message.index("```", start + len("```json"))
    payload = json.loads(message[start + len("```json") : end])
    assert "body" not in payload
