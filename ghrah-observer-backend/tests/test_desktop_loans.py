# SPDX-License-Identifier: Apache-2.0
"""跨应用接纳的身份、保管与一次提交。"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from ghrah_observer_backend.catalog import Catalog, Node
from ghrah_observer_backend.desktop.protocol import dispatch, encode
from ghrah_observer_backend.desktop.state import EDITOR, Desktop
from ghrah_observer_backend.desktop.topology import Topology
from ghrah_observer_backend.desktop.tree import Location

SOURCE = Node("project", "a", "subject", "1" * 32, "/components/subject/project.js", "main", None)
OTHER = Node("other", "b", "other", "2" * 32, "/components/other/other.js", "main", None)
CATALOG = Catalog(1, (SOURCE, OTHER))
SAMPLE = Path(__file__).parents[2] / "contracts/observer/desktop-v3.json"


def _send(desktop, action, target, *, error=None, v3=True, **args):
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
    result = dispatch(desktop, json.dumps(command), multi=True, loans=v3)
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
    d = Desktop(CATALOG, lenders=frozenset({"subject"}))
    owner, home, room = _launch(d, SOURCE.publication)
    borrower, window, _ = _launch(d, EDITOR)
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
    assert encode(snap, loans=True) == json.loads(SAMPLE.read_text())
    with pytest.raises(ValueError):
        encode(snap, multi=True)
    with pytest.raises(ValueError):
        encode(snap)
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
    _send(d, "return", room, binding=first, v3=False, error="INVALID_COMMAND")
    t = _send(d, "return", room, binding=first)
    assert t.attachment.children_of(home, "tabs")[-1] == room
    _lend(d, room, home, window, v3=False, error="INVALID_COMMAND")
    t = _lend(d, room, home, window)
    assert t.loans[0].binding != first
    _send(d, "return", room, binding=first, error="STALE_TARGET")
    _send(d, "return", room, binding=t.loans[0].binding)


def test_require_explicit_source_and_empty_guest_in_another_instance():
    d = Desktop(CATALOG)
    _send(d, "launch", EDITOR, error="STALE_TARGET")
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
        d.reconcile(Catalog(2, (replace(SOURCE, publication="a" * 32), OTHER)))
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
    assert dispatch(other, json.dumps(command), loans=True).error == "STALE_TARGET"
    assert other.snapshot() is untouched
    _send(d, "close", home)
    closed = d.snapshot()
    assert dispatch(d, json.dumps(command), loans=True).error == "STALE_REVISION"
    assert d.snapshot() is closed
    assert closed.topology.attachment.children_of(window, "guest") == (room,)
    returned = _send(d, "return", room, binding=binding)
    assert not returned.loans and returned.attachment.parent_of(room) is None
