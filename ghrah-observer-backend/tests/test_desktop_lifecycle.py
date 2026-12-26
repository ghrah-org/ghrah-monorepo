# SPDX-License-Identifier: Apache-2.0
"""同一实例多窗、内容拆合、未挂载保管和撤回的命令验收。"""

import json

import pytest
from ghrah_observer_backend.catalog import Catalog, Node
from ghrah_observer_backend.desktop.changes import Create, MoveContent, SplitContent
from ghrah_observer_backend.desktop.protocol import dispatch, encode
from ghrah_observer_backend.desktop.state import (
    PREFERENCES,
    Action,
    Command,
    Desktop,
    Rejection,
)
from ghrah_observer_backend.desktop.topology import Role
from ghrah_observer_backend.desktop.tree import Location

ROOM = Node("room", "domain", "room", "p", "/room.js", "main", None)
EDITOR = Node("editor", "other", "editor", "q", "/editor.js", "main", None)
CATALOG = Catalog(1, (ROOM, EDITOR))


def _apply(desktop, action, target, error=None, *, changed=True):
    before = desktop.snapshot()
    command = Command(before.catalog.revision, before.revision, action, target)
    assert desktop.execute(command) == error
    after = desktop.snapshot()
    if error or not changed:
        assert after is before
    else:
        assert after.revision == before.revision + 1
    return after.topology


def _launch(desktop, entry=ROOM.publication):
    topology = _apply(desktop, Action.LAUNCH, entry)
    app = topology.instances[-1].id
    (window,) = topology.windows_of(app)
    (content,) = topology.owned_by(app, Role.CONTENT)
    return app, window, content


@pytest.mark.parametrize("entry", [PREFERENCES, EDITOR.publication])
def test_single_content_has_no_tab_operations_and_restores_same_view(entry):
    desktop = Desktop(CATALOG)
    app, window, content = _launch(desktop, entry)
    tree = desktop.snapshot().topology
    assert tree.by_id[window].role is Role.SINGLE_WINDOW
    source = Location(window, "content")
    assert tree.attachment.parent_of(content) == source
    _apply(desktop, Create.WINDOW, app, Rejection.STALE_TARGET)
    _apply(desktop, Create.TAB, window, Rejection.STALE_TARGET)
    _apply(desktop, SplitContent(source), content, Rejection.STALE_TARGET)
    _apply(desktop, Action.CLOSE, window)
    restored = _apply(desktop, Action.SHOW, app)
    (new,) = restored.windows_of(app)
    assert new != window
    assert restored.attachment.children_of(new, "content") == (content,)


def test_close_one_of_two_windows_park_restore_and_exit():
    desktop = Desktop(CATALOG, tabbed=frozenset({"room"}))
    app, first, content = _launch(desktop)
    old = desktop.snapshot()
    opened = _apply(desktop, Create.WINDOW, app)
    _, second = opened.windows_of(app)
    assert len({app, first, second, content, opened.root}) == 5
    assert opened.attachment.children_of(opened.root, "main") == (first, second)
    assert encode(desktop.snapshot())["slots"][0]["children"] == [first, second]
    source, dest = Location(first, "tabs"), Location(second, "tabs")
    moved = _apply(desktop, MoveContent(source, dest), content)
    assert moved.ownership == opened.ownership
    assert moved.by_id[content] is old.topology.by_id[content]
    assert moved.attachment.parent_of(content) == dest
    assert old.topology.attachment.parent_of(content) == source

    _apply(desktop, Action.SHOW, app, Rejection.ALREADY_VISIBLE)
    one = _apply(desktop, Action.CLOSE, first)
    assert one.windows_of(app) == (second,)
    assert one.attachment.parent_of(content) == dest
    assert encode(desktop.snapshot())["slots"][0]["children"] == [second]
    parked = _apply(desktop, Action.CLOSE, second)
    assert parked.windows_of(app) == ()
    assert parked.ownership.path_to_root(content) == (content, app, parked.root)
    assert parked.attachment.unmounted == (content,)
    assert parked.attachment.path_to_root(content) is None
    restored = _apply(desktop, Action.SHOW, app)
    (third,) = restored.windows_of(app)
    assert third not in (first, second)
    assert restored.attachment.children_of(third, "tabs") == (content,)
    _apply(desktop, Action.CLOSE, second, Rejection.STALE_TARGET)
    _apply(desktop, Action.CLOSE, content, Rejection.STALE_TARGET)
    _apply(desktop, Action.CLOSE, third)
    exited = _apply(desktop, Action.EXIT, app)
    assert exited.instances == exited.surfaces == exited.attachment.unmounted == ()
    assert exited.ownership.nodes == exited.attachment.nodes == ()


def test_split_and_merge_once_per_revision_including_failed_merge():
    desktop = Desktop(CATALOG, tabbed=frozenset({"room"}))
    app, window, first = _launch(desktop)
    tabs = Location(window, "tabs")
    two = _apply(desktop, Create.TAB, window)
    _, second = two.attachment.children_of(window, "tabs")
    reordered = _apply(desktop, MoveContent(tabs, tabs, first), second)
    assert reordered.attachment.children_of(window, "tabs") == (second, first)
    _apply(desktop, MoveContent(tabs, tabs, first), second, changed=False)
    split = _apply(desktop, SplitContent(tabs), second)
    _, single = split.windows_of(app)
    source = Location(single, "content")
    assert split.attachment.parent_of(second) == source
    assert split.attachment.children_of(window, "tabs") == (first,)
    for action in (
        MoveContent(tabs, tabs),
        MoveContent(source, tabs, "gone"),
        MoveContent(source, tabs, second),
        MoveContent(source, Location(window, "unknown")),
        MoveContent(source, Location(single, "tabs")),
    ):
        _apply(desktop, action, second, Rejection.STALE_TARGET)
    merged = _apply(desktop, MoveContent(source, tabs, first), second)
    assert merged == reordered
    assert merged.by_id[second] is two.by_id[second]
    again = _apply(desktop, SplitContent(tabs), second)
    assert single not in again.by_id
    _apply(desktop, Action.CLOSE, single, Rejection.STALE_TARGET)
    _apply(desktop, MoveContent(source, tabs), second, Rejection.STALE_TARGET)
    _apply(desktop, Action.CLOSE, again.windows_of(app)[1])
    back = _apply(desktop, MoveContent(None, tabs), second)
    assert back.attachment.children_of(window, "tabs") == (first, second)


def test_no_transfer_between_instances_or_desktops_even_with_shared_catalog():
    desktop, other = (Desktop(CATALOG, tabbed=frozenset({"room", "editor"})) for _ in range(2))
    app, window, content = _launch(desktop)
    other_app, other_window, foreign = _launch(other)
    previous = other.snapshot()
    assert previous.topology.root != desktop.snapshot().topology.root
    _, editor, _ = _launch(desktop, EDITOR.publication)
    tabs = Location(window, "tabs")
    for dest in (other_window, editor):
        _apply(desktop, MoveContent(tabs, Location(dest, "tabs")), content, Rejection.STALE_TARGET)
    _apply(desktop, Create.WINDOW, other_app, Rejection.STALE_TARGET)
    _apply(desktop, MoveContent(None, tabs), foreign, Rejection.STALE_TARGET)
    _apply(desktop, Action.LAUNCH, ROOM.publication, Rejection.STALE_TARGET)
    _apply(desktop, Action.EXIT, app)
    assert other.snapshot() is previous
    assert desktop.snapshot().topology.attachment.children_of(
        desktop.snapshot().topology.root, "main"
    ) == (editor,)


def test_withdrawal_removes_multiple_instances_and_parked_items_in_one_commit():
    desktop = Desktop(CATALOG, tabbed=frozenset({"room"}))
    app, window, content = _launch(desktop)
    _apply(desktop, Create.WINDOW, app)
    _apply(desktop, Action.CLOSE, window)
    _launch(desktop, EDITOR.publication)
    prefs, _, _ = _launch(desktop, PREFERENCES)
    before = desktop.snapshot()
    assert before.topology.attachment.unmounted == (content,)
    desktop.reconcile(Catalog(2, CATALOG.nodes))
    updated = desktop.snapshot()
    assert updated.topology is before.topology and updated.revision == before.revision
    command = Command(1, updated.revision, Create.WINDOW, app)
    assert desktop.execute(command) == Rejection.STALE_REVISION
    desktop.reconcile(Catalog(3, ()))
    after = desktop.snapshot()
    assert after.revision == before.revision + 1
    assert after.topology.instances == (before.topology.instances[-1],)
    assert after.topology.attachment.unmounted == ()
    assert after.topology.surfaces == tuple(s for s in before.topology.surfaces if s.owner == prefs)
    desktop.reconcile(CATALOG)
    assert desktop.snapshot() is after


def test_malformed_commands_rejected_and_all_tabs_encoded():
    desktop = Desktop(CATALOG, tabbed=frozenset({"room"}))
    app, window, content = _launch(desktop)
    before = desktop.snapshot()
    for action in ("window", "tab", "split", "move"):
        command = dict(
            request=1,
            desktop=before.topology.root,
            catalog=1,
            revision=1,
            action=action,
            target=app,
        )
        assert dispatch(desktop, json.dumps(command)).error == "INVALID_COMMAND"
    assert desktop.snapshot() is before
    tree = _apply(desktop, Create.TAB, window)
    assert encode(desktop.snapshot())["slots"][1]["children"] == list(
        tree.attachment.children_of(window, "tabs")
    )
    _apply(desktop, Action.EXIT, app)
    _launch(desktop)
    _apply(desktop, Action.EXIT, app, Rejection.STALE_TARGET)
    _apply(desktop, MoveContent(None, Location(window, "tabs")), content, Rejection.STALE_TARGET)


def test_failed_split_cannot_overwrite_a_live_surface(monkeypatch):
    from uuid import UUID

    desktop = Desktop(CATALOG, tabbed=frozenset({"room"}))
    _, window, content = _launch(desktop)
    previous = desktop.snapshot()
    monkeypatch.setattr("ghrah_observer_backend.desktop.changes.uuid4", lambda: UUID(content))
    with pytest.raises(ValueError, match="覆盖"):
        desktop.execute(Command(1, 1, SplitContent(Location(window, "tabs")), content))
    assert desktop.snapshot() is previous
    assert previous.topology.attachment.children_of(window, "tabs") == (content,)
