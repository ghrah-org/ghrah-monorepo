# SPDX-License-Identifier: Apache-2.0
"""跨应用接纳的身份、保管与一次提交。"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from ghrah_observer_backend.catalog import Catalog, Node, Program
from ghrah_observer_backend.desktop.applications import Application, Applications
from ghrah_observer_backend.desktop.native import Operation, Signal, WindowEvent
from ghrah_observer_backend.desktop.protocol import dispatch, encode
from ghrah_observer_backend.desktop.state import Desktop
from ghrah_observer_backend.desktop.topology import Role, Topology
from ghrah_observer_backend.desktop.tree import Location

EDITOR = Node("note", "local", "note", "e" * 32, "/components/note/app.js", "main", None)
APPS = Applications((Application("note", "文本编辑器", frozenset({"tabs", "quote", "textFiles"})),))
SOURCE = Node("project", "a", "subject", "1" * 32, "/components/subject/project.js", "main", None)
OTHER = Node("other", "b", "other", "2" * 32, "/components/other/other.js", "main", None)
CATALOG = Catalog(1, (EDITOR, SOURCE, OTHER))
HOST = Node("host", "c", "host", "3" * 32, "/components/host/host.js", "main", None)
SAMPLE = Path(__file__).parents[2] / "contracts/observer/desktop-loan.json"


def _send(desktop, action, target, *, error=None, **args):
    prior = desktop.snapshot()
    command = dict(
        desktop=prior.topology.root,
        catalog=prior.catalog.revision,
        revision=prior.revision,
        request=prior.revision + 1,
        action=action,
        target=target,
        **args,
    )
    result = dispatch(desktop, json.dumps(command))
    assert result.error == error
    if error:
        assert desktop.snapshot() is prior
    else:
        assert desktop.snapshot().revision == prior.revision + 1
    return desktop.snapshot().topology


def _launch(d, entry):
    t = _send(d, "launch", entry)
    return t.instances[-1].id, t.surfaces[-2].id, t.surfaces[-1].id


def _lend(d, key, source, dest, **args):
    return _send(
        d,
        "lend",
        key,
        source={"parent": source, "slot": "tabs"},
        destination={"parent": dest, "slot": "guest"},
        expectedOccupant=None,
        **args,
    )


def _setup():
    d = Desktop(CATALOG, applications=APPS, lenders=frozenset({"subject"}))
    owner, home, room = _launch(d, SOURCE.publication)
    borrower, window, _ = _launch(d, EDITOR.publication)
    old = d.snapshot().topology
    t = _lend(d, room, home, window)
    assert t.ownership == old.ownership and t.surfaces == old.surfaces
    assert t.attachment.children_of(window, "guest") == (room,)
    return d, owner, home, room, borrower, window, t.loans[0].binding


def test_shared_snapshot_and_invalid_loans(monkeypatch):
    ids = iter(UUID(str(i) * 32) for i in "03456789")
    for module in ("state", "changes"):
        monkeypatch.setattr(f"ghrah_observer_backend.desktop.{module}.uuid4", lambda: next(ids))
    d, _, home, room, _, window, _ = _setup()
    snap = d.snapshot()
    assert encode(snap) == json.loads(SAMPLE.read_text())
    t = snap.topology
    (loan,) = t.loans
    for loans in (
        (),
        (loan, loan),
        (replace(loan, origin=Location(window, "tabs")),),
        (replace(loan, destination=Location(home, "guest")),),
    ):
        with pytest.raises(ValueError):
            Topology(t.root, t.instances, t.surfaces, t.attachment.slots, loans)


def test_loan_cannot_be_bypassed_or_replayed():
    d, _, home, room, _, window, first = _setup()
    t = _send(d, "newTab", home)
    _lend(d, t.surfaces[-1].id, home, window, error="STALE_TARGET")
    _send(
        d,
        "move",
        room,
        source=dict(parent=window, slot="guest"),
        destination=dict(parent=home, slot="tabs"),
        before=None,
        error="STALE_TARGET",
    )
    _send(d, "return", room, binding=None, error="INVALID_COMMAND")
    t = _send(d, "return", room, binding=first)
    assert t.attachment.children_of(home, "tabs")[-1] == room
    _lend(d, room, home, window, extra=True, error="INVALID_COMMAND")
    t = _lend(d, room, home, window)
    assert t.loans[0].binding != first
    _send(d, "return", room, binding=first, error="STALE_TARGET")
    _send(d, "return", room, binding=t.loans[0].binding)


def test_editor_without_loan_permissions():
    d = Desktop(CATALOG, applications=APPS, tabbed=frozenset({"subject"}))
    _, window, _ = _launch(d, EDITOR.publication)
    _, home, room = _launch(d, SOURCE.publication)
    _lend(d, room, home, window, error="STALE_TARGET")


def test_require_explicit_source_and_empty_guest_in_another_instance():
    d, _, home, room, _, window, binding = _setup()
    _send(d, "return", room, binding=binding)
    _, other, item = _launch(d, OTHER.publication)
    _lend(d, item, other, window, error="STALE_TARGET")
    _lend(d, room, home, other, error="STALE_TARGET")
    _lend(d, room, home, home, error="STALE_TARGET")
    _lend(d, room, other, window, error="STALE_TARGET")
    _send(
        d,
        "lend",
        room,
        source=dict(parent=home, slot="tabs"),
        destination=dict(parent=window, slot="guest"),
        expectedOccupant=room,
        error="INVALID_COMMAND",
    )


@pytest.mark.parametrize("action", ["close", "exit"])
def test_borrower_returns_to_original_window(action):
    d, _, home, room, borrower, window, _ = _setup()
    t = _send(d, action, window if action == "close" else borrower)
    assert not t.loans
    assert t.attachment.children_of(home, "tabs") == (room,)


def test_closed_origin_cannot_steal_or_retarget_loan():
    d, owner, home, room, borrower, window, _ = _setup()
    t = _send(d, "close", home)
    assert t.loans[0].origin is None
    t = _send(d, "show", owner)
    assert t.attachment.parent_of(room) == Location(window, "guest")
    new = t.windows_of(owner)[0]
    t = _send(d, "exit", borrower)
    assert not t.loans and t.attachment.parent_of(room) is None
    t = _send(d, "move", room, source=None, destination=dict(parent=new, slot="tabs"), before=None)
    assert t.by_id[room].owner == owner


@pytest.mark.parametrize("withdraw", [False, True])
def test_owner_exit_or_republication_removes_guest_only(withdraw):
    d, owner, _, room, borrower, window, _ = _setup()
    if withdraw:
        d.reconcile(Catalog(2, (EDITOR, replace(SOURCE, publication="a" * 32), OTHER)))
        t = d.snapshot().topology
    else:
        t = _send(d, "exit", owner)
    assert not t.loans and room not in t.by_id
    assert not t.attachment.children_of(window, "guest")
    assert t.windows_of(borrower) == (window,)
    assert len(t.attachment.children_of(window, "tabs")) == 1


def test_other_desktop_and_late_confirmation_cannot_reclaim_content():
    d, _, home, room, _, window, binding = _setup()
    other, *_ = _setup()
    seen = d.snapshot()
    command = dict(
        desktop=seen.topology.root,
        catalog=seen.catalog.revision,
        revision=seen.revision,
        action="return",
        target=room,
        binding=binding,
        request=4,
    )
    untouched = other.snapshot()
    assert dispatch(other, json.dumps(command)).error == "STALE_TARGET"
    assert other.snapshot() is untouched
    _send(d, "close", home)
    closed = d.snapshot()
    assert dispatch(d, json.dumps(command)).error == "STALE_REVISION"
    assert d.snapshot() is closed
    assert closed.topology.attachment.children_of(window, "guest") == (room,)
    returned = _send(d, "return", room, binding=binding)
    assert not returned.loans and returned.attachment.parent_of(room) is None


def test_configured_hosts_accept_room_and_native_guest_is_allowed():
    d = Desktop(
        Catalog(1, (SOURCE, HOST)), lenders=frozenset({"subject"}), borrow_hosts=frozenset({"host"})
    )
    _, home, room = _launch(d, SOURCE.publication)
    _, window, _ = _launch(d, HOST.publication)
    t = _lend(d, room, home, window)
    assert t.attachment.children_of(window, "guest") == (room,)
    payload = encode(d.snapshot())
    assert payload["hosts"] == [HOST.publication]
    assert payload["lenders"] == [SOURCE.publication]

    program = Program("4" * 32, "Blender")
    native = Desktop(
        Catalog(1, (SOURCE,), (program,)),
        native_entries=frozenset({program.publication}),
        lenders=frozenset({"subject"}),
        borrow_programs=frozenset({"Blender"}),
    )
    _send(native, "launch", SOURCE.publication)
    _send(native, "launch", program.publication)
    owner = next(
        a.id for a in native.snapshot().topology.instances if a.entry == SOURCE.publication
    )
    native_app = next(
        a.id for a in native.snapshot().topology.instances if a.entry == program.publication
    )
    assert native.observe(native_app, Signal.STARTED) is None
    assert native.observe(native_app, WindowEvent(1, Operation.MAP, 1, "Blender")) is None
    snap = native.snapshot()
    host = snap.topology.owned_by(native_app, Role.NATIVE_WINDOW)[0]
    home = snap.topology.windows_of(owner)[0]
    room = snap.topology.owned_by(owner, Role.CONTENT)[0]
    t = _lend(native, room, home, host)
    assert t.attachment.children_of(host, "guest") == (room,)
    payload = encode(native.snapshot())
    assert payload["hosts"] == [program.publication]
