# SPDX-License-Identifier: Apache-2.0
"""从适配器的窗口事实回放，双树和请求均经 Desktop 提交。"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from ghrah_observer_backend.catalog import Catalog, Node
from ghrah_observer_backend.desktop.applications import Application, Applications
from ghrah_observer_backend.desktop.changes import Create, Lend, MoveContent, SplitContent
from ghrah_observer_backend.desktop.native import (
    Inventory,
    Operation,
    Phase,
    Reply,
    RequestState,
    Signal,
    WindowEvent,
)
from ghrah_observer_backend.desktop.protocol import dispatch, encode, structure
from ghrah_observer_backend.desktop.state import Action, Command, Desktop, Rejection
from ghrah_observer_backend.desktop.topology import Role, Topology
from ghrah_observer_backend.desktop.tree import Location

EDITOR = Node("note", "local", "note", "e" * 32, "/components/note/app.js", "main", None)
APPS = Applications((Application("note", "文本编辑器", frozenset({"tabs", "quote", "textFiles"})),))
SAMPLE = json.loads(
    (Path(__file__).parents[2] / "contracts/observer/native-replay.json").read_text()
)
ENTRY = SAMPLE["entry"]
NATIVE = Node("gui", "gui-domain", "gui", ENTRY, "/components/gui/view.js", "main", None)
WEB = Node("room", "subject", "room", "a" * 32, "/components/room/view.js", "main", None)
CATALOG = Catalog(1, (NATIVE, WEB))
STALE = Rejection.STALE_TARGET
MAIN = WindowEvent(1, Operation.MAP, 1, "Blender")
RESULT = WindowEvent(2, Operation.MAP, 2, "Blender Render")


def _desktop():
    return Desktop(
        Catalog(1, (EDITOR, NATIVE, WEB)),
        applications=APPS,
        native_entries=frozenset({ENTRY}),
        lenders=frozenset({"room", "gui"}),
    )


def _command(desktop, action, target):
    snap = desktop.snapshot()
    return desktop.execute(Command(snap.catalog.revision, snap.revision, action, target))


def _start(desktop):
    assert _command(desktop, Action.LAUNCH, ENTRY) is None
    app = desktop.snapshot().sessions[0].instance
    assert desktop.observe(app, Signal.STARTED) is None
    return app


@pytest.fixture
def opened():
    desktop = _desktop()
    app = _start(desktop)
    assert desktop.observe(app, MAIN) is None
    assert desktop.observe(app, RESULT) is None
    main, result = desktop.snapshot().topology.windows_of(app)
    return desktop, app, main, result


def test_render_twice_and_compare_shared_structure(monkeypatch):
    ids = iter(UUID(str(i) * 32) for i in (0, 2, 3, 4, 5))
    for module in ("state", "changes"):
        monkeypatch.setattr(f"ghrah_observer_backend.desktop.{module}.uuid4", lambda: next(ids))
    desktop = _desktop()
    app = _start(desktop)
    surfaces = {}
    for row in SAMPLE["events"]:
        event = WindowEvent(row["seq"], Operation[row["op"]], row["mapping"], row.get("title", ""))
        if event.op is Operation.WITHDRAW:
            assert _command(desktop, Action.CLOSE, surfaces[event.mapping]) is None
        assert desktop.observe(app, event) is None
        snap = desktop.snapshot()
        session = snap.session(app)
        if event.op is Operation.MAP:
            surfaces[event.mapping] = session.windows[-1].surface
        visible = tuple(surfaces[m] for m in row["visible"])
        assert snap.revision == row["revision"] and session.seq == event.seq
        assert session.requests == ()
        assert snap.topology.windows_of(app) == visible
        assert snap.topology.attachment.children_of(snap.topology.root, "main") == visible
        for number, surface in surfaces.items():
            assert session.current(number, surface) == (number in row["visible"])
            if surface in visible:
                assert snap.topology.ownership.path_to_root(surface) == (
                    surface,
                    app,
                    snap.topology.root,
                )
                assert snap.topology.attachment.path_to_root(surface) == (
                    surface,
                    snap.topology.root,
                )
        if event.seq == SAMPLE["after"]:
            assert structure(snap) == SAMPLE["structure"]
            assert encode(snap) == json.loads(
                (Path(__file__).parents[2] / "contracts/observer/desktop-native.json").read_text()
            )
        assert desktop.observe(app, event) is None
        assert desktop.snapshot() is snap
    assert surfaces[2] != surfaces[5]


def test_launch_failure_and_no_fake_web_window():
    desktop = _desktop()
    assert _command(desktop, Action.LAUNCH, ENTRY) is None
    snap = desktop.snapshot()
    (session,) = snap.sessions
    app = session.instance
    assert session.phase is Phase.STARTING and not snap.topology.surfaces
    assert desktop.observe(app, MAIN) == STALE
    assert _command(desktop, Action.LAUNCH, ENTRY) == STALE
    assert _command(desktop, Action.SHOW, app) == STALE
    assert _command(desktop, Create.WINDOW, app) == STALE
    assert desktop.snapshot() is snap
    assert desktop.observe(app, Signal.START_FAILED) is None
    assert not desktop.snapshot().topology.instances and not desktop.snapshot().sessions
    replacement = _start(desktop)
    assert app != replacement
    assert desktop.observe(app, Signal.STARTED) == STALE
    assert desktop.observe(replacement, Signal.START_FAILED) == STALE


def test_close_refusal_timeout_and_late_confirmation_after_key_reuse(opened):
    desktop, app, main, result = opened
    original = desktop.snapshot()
    assert _command(desktop, Action.CLOSE, result) is None
    (first,) = desktop.snapshot().session(app).requests
    assert first.target == result and first.state is RequestState.PENDING
    assert _command(desktop, Action.CLOSE, result) == STALE
    assert desktop.observe(app, Reply(first.id, RequestState.UNKNOWN)) is None
    assert desktop.snapshot().session(app).requests[0].state is RequestState.UNKNOWN
    assert _command(desktop, Action.CLOSE, result) == STALE
    assert desktop.observe(app, Reply(first.id, RequestState.REFUSED)) is None
    assert _command(desktop, Action.CLOSE, result) is None
    (second,) = desktop.snapshot().session(app).requests
    assert second.id != first.id
    assert desktop.observe(app, Reply(first.id, RequestState.REFUSED)) == STALE
    assert desktop.snapshot().topology is original.topology
    assert desktop.snapshot().revision == original.revision
    assert desktop.observe(app, WindowEvent(3, Operation.WITHDRAW, 2)) is None
    assert desktop.observe(app, WindowEvent(4, Operation.MAP, 4, RESULT.title)) is None
    snap = desktop.snapshot()
    same, reopened = snap.topology.windows_of(app)
    assert same == main and reopened != result
    assert not snap.session(app).requests
    assert not snap.session(app).current(2, reopened)
    assert not snap.session(app).current(4, result)
    assert desktop.observe(app, Reply(second.id, RequestState.REFUSED)) == STALE
    assert _command(desktop, Action.CLOSE, result) == STALE
    assert desktop.observe(app, RESULT) is None
    assert desktop.snapshot() is snap


def test_gap_waits_for_complete_inventory_and_commits_one_diff(opened):
    desktop, app, main, result = opened
    assert _command(desktop, Action.CLOSE, result) is None
    before = desktop.snapshot()
    assert desktop.observe(app, WindowEvent(4, Operation.MAP, 4)) is None
    assert desktop.observe(app, WindowEvent(6, Operation.RAISE, 4)) is None
    assert desktop.observe(app, WindowEvent(3, Operation.WITHDRAW, 2)) is None
    paused = desktop.snapshot()
    assert paused.topology is before.topology and paused.revision == before.revision
    session = paused.session(app)
    assert session.seq == 2 and session.waiting_for == 6
    assert not session.current(1, main)
    assert _command(desktop, Action.CLOSE, main) == STALE
    assert desktop.observe(app, Inventory(5, ())) == STALE
    assert desktop.snapshot() is paused
    assert (
        desktop.observe(app, Inventory(6, ((1, "Scene"), (4, "Render"), (5, "Settings")))) is None
    )
    after = desktop.snapshot()
    assert after.revision == before.revision + 1
    assert after.session(app).current(1, main) and not after.session(app).requests
    assert after.session(app).windows[0].title == "Scene"
    assert len(after.topology.windows_of(app)) == 3 and result not in after.topology.by_id
    assert desktop.observe(app, WindowEvent(6, Operation.MAP, 6)) is None
    assert desktop.observe(app, Inventory(7, ())) == STALE
    assert desktop.snapshot() is after


def test_conflicting_sequence_and_retired_mapping_never_resurrect(opened):
    desktop, app, main, result = opened
    assert desktop.observe(app, WindowEvent(3, Operation.WITHDRAW, 2)) is None
    assert desktop.observe(app, WindowEvent(4, Operation.RENAME, 1, "Changed")) is None
    snap = desktop.snapshot()
    assert snap.session(app).windows[0].title == "Changed"
    assert desktop.observe(app, WindowEvent(4, Operation.WITHDRAW, 1)) is None
    paused = desktop.snapshot()
    assert paused.session(app).waiting_for == 4
    assert desktop.observe(app, Inventory(4, ((2, "stale"),))) == STALE
    assert desktop.snapshot() is paused
    assert desktop.observe(app, Inventory(4, ((1, "Scene"),))) is None
    assert desktop.snapshot().session(app).current(1, main)
    assert desktop.snapshot().topology is snap.topology
    assert desktop.observe(app, WindowEvent(5, Operation.RAISE, 2)) is None
    assert desktop.snapshot().session(app).waiting_for == 5
    assert result not in desktop.snapshot().topology.by_id


def test_main_can_disappear_first_and_zero_windows_is_not_exit(opened):
    desktop, app, _, result = opened
    assert desktop.observe(app, WindowEvent(3, Operation.WITHDRAW, 1)) is None
    assert desktop.snapshot().topology.windows_of(app) == (result,)
    assert desktop.observe(app, WindowEvent(4, Operation.WITHDRAW, 2)) is None
    assert desktop.snapshot().topology.windows_of(app) == ()
    assert desktop.snapshot().session(app).phase is Phase.RUNNING
    assert _command(desktop, Action.SHOW, app) == STALE
    assert _command(desktop, Create.WINDOW, app) == STALE
    assert desktop.observe(app, WindowEvent(5, Operation.MAP, 5)) is None
    before = desktop.snapshot()
    assert _command(desktop, Action.EXIT, app) is None
    assert desktop.snapshot().session(app).requests[0].target == app
    assert desktop.snapshot().topology is before.topology
    assert desktop.observe(app, Signal.EXITED) is None
    assert not desktop.snapshot().topology.instances and not desktop.snapshot().sessions
    new = _start(desktop)
    assert new != app and desktop.observe(app, Signal.EXITED) == STALE
    assert desktop.observe(app, MAIN) == STALE
    assert desktop.snapshot().session(new).seq == 0


def test_display_loss_is_not_process_exit(opened):
    desktop, app, _, result = opened
    assert _command(desktop, Action.CLOSE, result) is None
    assert _command(desktop, Action.EXIT, app) is None
    assert desktop.observe(app, Signal.DISPLAY_LOST) is None
    snap = desktop.snapshot()
    assert snap.revision == 4 and not snap.topology.surfaces
    assert snap.session(app).phase is Phase.DISPLAY_LOST
    assert [r.target for r in snap.session(app).requests] == [app]
    for fact in (Signal.STARTED, WindowEvent(3, Operation.MAP, 3), Inventory(3, ())):
        assert desktop.observe(app, fact) == STALE
    assert desktop.snapshot() is snap
    assert desktop.observe(app, Signal.EXITED) is None
    assert not desktop.snapshot().topology.instances


def test_revoke_publication_while_room_is_on_loan(opened):
    desktop, app, main, _ = opened
    other = _desktop()
    _start(other)
    assert other.observe(app, Signal.EXITED) == STALE
    assert _command(desktop, Action.LAUNCH, WEB.publication) is None
    assert _command(desktop, Action.LAUNCH, EDITOR.publication) is None
    snap = desktop.snapshot()
    tree = snap.topology
    _, room, editor = tree.instances
    (tab,) = tree.owned_by(room.id, Role.CONTENT)
    source = tree.attachment.parent_of(tab)
    destination = Location(tree.windows_of(editor.id)[0], "guest")
    assert snap.allowed == frozenset({(WEB.publication, EDITOR.publication)})
    for action, target in (
        (Create.TAB, main),
        (Create.WINDOW, app),
        (SplitContent(Location(main, "tabs")), main),
        (MoveContent(source, Location(main, "tabs")), tab),
        (Lend(source, Location(main, "guest")), tab),
        (Lend(Location(main, "tabs"), destination), main),
    ):
        assert _command(desktop, action, target) == STALE
        assert desktop.snapshot() is snap
    assert _command(desktop, Lend(source, destination), tab) is None
    loaned = desktop.snapshot()
    desktop.reconcile(Catalog(2, (WEB, replace(NATIVE, publication="b" * 32), EDITOR)))
    after = desktop.snapshot()
    assert after.revision == loaned.revision + 1 and not after.sessions
    assert after.topology.instances == (room, editor)
    assert after.topology.loans == loaned.topology.loans
    assert after.topology.attachment.parent_of(tab) == destination
    assert desktop.observe(app, Signal.EXITED) == STALE
    assert _command(desktop, Action.LAUNCH, ENTRY) == STALE


@pytest.mark.parametrize("slot", ["tabs", "content", "guest"])
def test_native_is_a_leaf_even_when_the_slot_would_be_empty(opened, slot):
    desktop, _, main, _ = opened
    tree = desktop.snapshot().topology
    with pytest.raises(ValueError):
        Topology(
            tree.root,
            tree.instances,
            tree.surfaces,
            {**tree.attachment.slots, Location(main, slot): ()},
        )


@pytest.mark.parametrize("action", ["map", "withdraw", "exited", "report", "reply"])
def test_browser_cannot_inject_adapter_events(action):
    desktop = _desktop()
    before = desktop.snapshot()
    command = dict(
        request=1, catalog=1, revision=0, action=action, target=ENTRY, desktop=before.topology.root
    )
    assert dispatch(desktop, json.dumps(command)).error == "INVALID_COMMAND"
    assert desktop.snapshot() is before
    assert encode(before)["native"] == [ENTRY]


def test_invalid_session_or_event_cannot_publish_partial_structures(opened):
    desktop, _, _, _ = opened
    snap = desktop.snapshot()
    with pytest.raises(ValueError):
        Desktop(CATALOG, native_entries=frozenset({EDITOR.publication}))
    with pytest.raises(ValueError):
        replace(snap, sessions=())
    with pytest.raises(ValueError):
        replace(snap, sessions=(replace(snap.sessions[0], windows=()),))
    for invalid in (0, -1, True, 2**53, "1"):
        with pytest.raises(ValueError):
            WindowEvent(invalid, Operation.MAP, invalid)
        with pytest.raises(ValueError):
            Inventory(3, ((invalid, "bad"),))
    with pytest.raises(ValueError):
        Inventory(3, ((1, "same"), (1, "same")))
    with pytest.raises(ValueError):
        WindowEvent(3, Operation.MAP, 1)
    with pytest.raises(ValueError):
        WindowEvent(2, Operation.WITHDRAW, 3)
    assert desktop.snapshot() is snap


def test_reconnect_needs_inventory_even_without_another_increment(opened):
    desktop, app, main, result = opened
    before = desktop.snapshot()
    assert desktop.observe(app, Signal.RESYNC) is None
    assert not desktop.snapshot().session(app).current(1, main)
    assert desktop.observe(app, Inventory(1, ())) == STALE
    assert desktop.observe(app, Inventory(2, ((2, RESULT.title), (1, MAIN.title)))) is None
    after = desktop.snapshot()
    assert after.session(app).current(1, main) and after.session(app).current(2, result)
    assert after.topology is before.topology
    assert after.topology.windows_of(app) == (main, result)
    assert after.revision == before.revision


def test_two_providers_have_independent_sequences_and_pause_states():
    desktop = Desktop(CATALOG, native_entries=frozenset({ENTRY, WEB.publication}))
    first = _start(desktop)
    assert _command(desktop, Action.LAUNCH, WEB.publication) is None
    second = desktop.snapshot().sessions[1].instance
    assert desktop.observe(second, Signal.STARTED) is None
    assert desktop.observe(second, Signal.RESYNC) is None
    assert desktop.observe(second, Inventory(0, ())) is None
    for owner in (first, second):
        assert desktop.observe(owner, MAIN) is None
    one, two = desktop.snapshot().topology.surfaces
    assert desktop.observe(first, WindowEvent(3, Operation.RAISE, 1)) is None
    assert desktop.observe(first, Signal.RESYNC) is None
    snap = desktop.snapshot()
    assert snap.session(first).waiting_for == 3
    assert not snap.session(first).current(1, one.id)
    assert snap.session(second).current(1, two.id)
    assert not snap.session(second).current(1, one.id)
    assert desktop.observe(first, Signal.EXITED) is None
    assert desktop.snapshot().session(second) is snap.session(second)
    assert desktop.snapshot().topology.surfaces == (two,)


def test_topology_rejects_web_content_owned_by_native_instance(opened):
    desktop, _, _, _ = opened
    tree = desktop.snapshot().topology
    mixed = (*tree.surfaces, replace(tree.surfaces[0], id="extra", role=Role.CONTENT))
    with pytest.raises(ValueError, match="混合持有"):
        Topology(tree.root, tree.instances, mixed, tree.attachment.slots)
