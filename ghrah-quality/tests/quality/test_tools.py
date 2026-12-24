# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""只读工具面：路径闸门与三种工具的输出形状。"""

from __future__ import annotations

import json

from ghrah.subject.quality.engine.tools import PackageToolbox

from .domain_helpers import make_package


def _toolbox(tmp_path):
    package = make_package(
        tmp_path / "pkg",
        scripts={"export": "import json\nprint('{}')\n"},
    )
    return package, PackageToolbox(package)


def test_read_file_returns_slice(tmp_path):
    _, toolbox = _toolbox(tmp_path)
    payload = json.loads(
        toolbox.call("read_file", {"path": "skills/demo-guide/SKILL.md", "limit": 10})
    )

    assert payload["ok"] is True
    assert payload["returned"] == 10
    assert payload["truncated"] is True


def test_path_traversal_is_rejected(tmp_path):
    _, toolbox = _toolbox(tmp_path)
    for path in ("../secrets.txt", "/etc/passwd", "skills/../../x"):
        payload = json.loads(toolbox.call("read_file", {"path": path}))
        assert payload["ok"] is False


def test_symlink_escape_is_rejected(tmp_path):
    package, toolbox = _toolbox(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = package / "skills" / "demo-guide" / "escape.txt"
    try:
        link.symlink_to(outside)
    except OSError, NotImplementedError:
        return  # 环境不允许建链接时跳过
    payload = json.loads(toolbox.call("read_file", {"path": "skills/demo-guide/escape.txt"}))
    assert payload["ok"] is False


def test_list_dir_returns_entries(tmp_path):
    _, toolbox = _toolbox(tmp_path)
    payload = json.loads(toolbox.call("list_dir", {"path": "skills/demo-guide"}))

    names = {entry["name"] for entry in payload["entries"]}
    assert "SKILL.md" in names
    assert "scripts" in names


def test_grep_finds_lines_with_numbers(tmp_path):
    _, toolbox = _toolbox(tmp_path)
    payload = json.loads(toolbox.call("grep", {"pattern": "Demo", "max_hits": 5}))

    assert payload["ok"] is True
    assert payload["hits"]
    hit = payload["hits"][0]
    assert hit["path"].startswith("skills/")
    assert hit["line"] >= 1


def test_grep_rejects_bad_regex(tmp_path):
    _, toolbox = _toolbox(tmp_path)
    payload = json.loads(toolbox.call("grep", {"pattern": "([unclosed"}))
    assert payload["ok"] is False


def test_unknown_tool_reports_error(tmp_path):
    _, toolbox = _toolbox(tmp_path)
    payload = json.loads(toolbox.call("shell", {"command": "rm -rf /"}))
    assert payload["ok"] is False
    assert "未知工具" in payload["error"]


def test_binary_file_is_not_read_as_text(tmp_path):
    package, toolbox = _toolbox(tmp_path)
    binary = package / "skills" / "demo-guide" / "blob.bin"
    binary.write_bytes(b"\x00\x01\x02")
    payload = json.loads(toolbox.call("read_file", {"path": "skills/demo-guide/blob.bin"}))
    assert payload["ok"] is False
