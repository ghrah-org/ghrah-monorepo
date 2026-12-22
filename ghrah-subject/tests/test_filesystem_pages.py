from dataclasses import replace

import pytest
from ghrah.legacy.ability.records import MAX_TOOL_BYTES, encode_tool_json
from ghrah.legacy.errors import CoreError
from ghrah_subject import fs_read_page, fs_search_page
from ghrah_subject.fs_tools import WorkspaceFileScope, read


@pytest.fixture
def scope(tmp_path):
    return WorkspaceFileScope(
        tmp_path, (tmp_path,), (), instance=("owner", "project", "agent", "run")
    )


def pages(scope, member, args):
    for _ in range(100):
        page = read(scope, member, args, paged=True)
        assert len(encode_tool_json(page).encode()) <= MAX_TOOL_BYTES
        yield page
        if page["next_cursor"] is None:
            return
        args = {**args, "cursor": page["next_cursor"]}
    pytest.fail("游标未能在预期页数内抵达末尾")


@pytest.mark.parametrize("size", [1 << 20, (1 << 20) + 1, 100 << 20])
def test_read_first_line_does_not_scan_or_decode_tail(scope, monkeypatch, size):
    path = scope.cwd / "note"
    with path.open("wb") as f:
        f.write(b"first\r\n\xff")
        f.truncate(size)

    positions = []
    wrapper = fs_read_page.TextIOWrapper

    class ObserveRead(wrapper):
        def read(self, count=-1):
            text = super().read(count)
            positions.append(self.buffer.tell())
            return text

    monkeypatch.setattr(fs_read_page, "TextIOWrapper", ObserveRead)
    args = {"file_path": "note", "limit": 1}
    first = read(scope, "read_file", args, paged=True)
    assert first["content"] == "1: first"
    assert first["total_lines"] is None and first["stop_reason"] == "line_limit"
    assert 0 < max(positions) < 65536
    with pytest.raises(CoreError) as exc:
        read(scope, "read_file", {**args, "cursor": first["next_cursor"]}, paged=True)
    assert exc.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_raw_pages_reassemble_exact_text_and_count_lines(scope, encoding):
    # CRLF 跨过 4096 字符块，长行包含多字节字符及 JSON 转义。
    text = "中" * 4095 + "\r\n" + ('𠮷"\t\\' * 12000) + "\u2028" + "last"
    (scope.cwd / "note").write_bytes(text.encode(encoding))
    args = {"file_path": "note", "encoding": encoding}
    result = list(pages(scope, "read_file", args))
    assert len(result) > 2
    assert "".join(page["content"] for page in result) == text
    assert all(page["total_lines"] is None for page in result[:-1])
    assert result[1]["starts_mid_line"] and result[-1]["total_lines"] == 3
    beyond = list(pages(scope, "read_file", {**args, "offset": 3}))
    assert beyond[-1]["content"] == "" and beyond[-1]["total_lines"] == 3


def test_search_continues_across_files_with_and_without_matches(scope):
    for n in range(9):
        with (scope.cwd / f"{n}.txt").open("wb") as f:
            f.write((b"HIT\n" if n in (0, 8) else b"miss\n") + b"x" * (1 << 20))
    (scope.cwd / "binary.txt").write_bytes(b"HIT\n" + b"x" * 100000 + b"\x00")
    (scope.cwd / "other.js").write_text("HIT")
    args = {"path": ".", "pattern": "^hit$", "ignore_case": True, "include": "*.txt"}
    result = list(pages(scope, "search_files", args))
    assert result[0]["matches"][0]["file"].endswith("/0.txt")
    assert result[0]["truncated"] and result[0]["total"] is None
    assert any(not page["matches"] and page["next_cursor"] for page in result)
    assert [m["file"] for page in result for m in page["matches"]] == [
        str(scope.cwd / f"{n}.txt") for n in (0, 8)
    ]
    assert result[-1]["total"] == 2 and not result[-1]["truncated"]


def test_search_preserves_context_and_partial_matches_at_terminal_stop(scope, monkeypatch):
    (scope.cwd / "note").write_text("before\nHIT 1\nHIT 2\nafter\n" + "x" * 5000)
    monkeypatch.setattr(fs_search_page, "MAX_LINE_CHARS", 4096)
    args = {"path": "note", "pattern": "HIT", "max_results": 1, "context_lines": 2}
    result = list(pages(scope, "search_files", args))
    assert [(m["line"], m["text"]) for page in result for m in page["matches"]] == [
        (2, "before\nHIT 1\nHIT 2\nafter"),
        (3, "before\nHIT 1\nHIT 2\nafter"),
    ]
    assert result[-1]["stop_reason"] == "regex_line_limit" and result[-1]["total"] is None


@pytest.mark.parametrize(
    ("member", "args"),
    [
        ("read_file", {"file_path": "note", "limit": 1}),
        ("search_files", {"path": ".", "pattern": "HIT", "max_results": 1}),
    ],
)
def test_cursor_replay_file_and_authority_changes(scope, member, args):
    note = scope.cwd / "note"
    note.write_text("HIT first\nHIT second\n")
    first = read(scope, member, args, paged=True)
    resume = {**args, "cursor": first["next_cursor"]}
    second = read(scope, member, resume, paged=True)
    replay = read(scope, member, resume, paged=True)
    key = "content" if member == "read_file" else "matches"
    assert replay[key] == second[key]
    for changed, code in (
        (replace(scope, read=()), "ACCESS_DENIED"),
        (replace(scope, workspace=("other",)), "WORKSPACE_CURSOR_STALE"),
        (replace(scope, instance=("other",)), "WORKSPACE_CURSOR_STALE"),
    ):
        with pytest.raises(CoreError) as exc:
            read(changed, member, resume, paged=True)
        assert exc.value.code == code
    override = {"limit": 2} if member == "read_file" else {"pattern": "other"}
    with pytest.raises(CoreError) as exc:
        read(scope, member, {**resume, **override}, paged=True)
    assert exc.value.code == "WORKSPACE_CURSOR_STALE"
    note.write_text("replacement\n")
    with pytest.raises(CoreError) as exc:
        read(scope, member, resume, paged=True)
    assert exc.value.code == "WORKSPACE_CURSOR_STALE"


def test_search_output_budget_keeps_exactly_once_across_pages(scope):
    note = scope.cwd / "note"
    line = '"\\汉' * 630
    note.write_text((line + "\n") * 25)
    args = {"path": "note", "pattern": "汉"}
    result = list(pages(scope, "search_files", args))
    assert result[0]["stop_reason"] == "output_budget"
    assert [m["line"] for page in result for m in page["matches"]] == list(range(1, 26))
    assert result[-1]["total"] == 25


def test_search_regex_timeout_keeps_found_matches(scope):
    note = scope.cwd / "note"
    note.write_text("HIT\n" + "a" * 20000 + "!")
    args = {"path": "note", "pattern": r"^HIT$|^(a+)+$", "context_lines": 1}
    (page,) = pages(scope, "search_files", args)
    assert page["stop_reason"] == "regex_timeout" and page["total"] is None
    assert page["truncated"] and page["matches"][0]["text"] == "HIT"


def test_deep_offset_returns_progress_before_first_selected_line(scope, monkeypatch):
    (scope.cwd / "note").write_text("skipped\n" * 40 + "answer")
    monkeypatch.setattr(fs_read_page, "SCAN_BYTES", 32)
    args = {"file_path": "note", "offset": 40, "limit": 1}
    result = list(pages(scope, "read_file", args))
    assert result[0]["content"] == "" and result[0]["stop_reason"] == "scan_budget"
    assert "".join(page["content"] for page in result) == "41: answer"
    assert result[-1]["total_lines"] == 41
