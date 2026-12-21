import pytest
from ghrah.legacy.errors import CoreError
from ghrah_subject.fs_tools import OPERATIONS, WorkspaceFileScope, read


def test_subject_filesystem_read_extent_and_implementation(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    note = root / "note.txt"
    note.write_text("first\nsecond\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.write_text("private", encoding="utf-8")
    (root / "link").symlink_to(outside)
    scope = WorkspaceFileScope(root, (root,), (root,), 1)
    result = read(scope, "read_file", {"file_path": "note.txt", "offset": 1, "limit": 1})
    assert result["content"] == "2: second"
    assert len(read(scope, "search_files", {"path": ".", "pattern": "sec.nd"})["matches"]) == 1
    for path in ("link", "../outside"):
        with pytest.raises(CoreError) as failure:
            read(scope, "read_file", {"file_path": path})
        assert failure.value.code == "ACCESS_DENIED"

    OPERATIONS["edit_file"][0](
        root, {"file_path": "note.txt", "old_str": "second", "new_str": "changed"}
    )
    OPERATIONS["move_file"][0](
        root, {"source_path": "note.txt", "destination_path": "sub/next.txt"}
    )
    moved = root / "sub" / "next.txt"
    assert not note.exists() and moved.read_text(encoding="utf-8") == "first\nchanged\n"
    OPERATIONS["delete_file"][0](root, {"file_path": "sub/next.txt"})
    assert not moved.exists()
