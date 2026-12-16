# SPDX-License-Identifier: Apache-2.0
"""两棵树的索引、结构校验和脱离分支。"""

from dataclasses import FrozenInstanceError, replace

import pytest
from ghrah_observer_backend.desktop.topology import (
    ApplicationInstance,
    DesktopSurface,
    Role,
    Topology,
)
from ghrah_observer_backend.desktop.tree import Location, NodeTree
from ghrah_observer_backend.surface import Surface

MAIN = Location("D", "main")
TABS = Location("W", "tabs")
A = ApplicationInstance("A", "p")
B = ApplicationInstance("B", "q")
WINDOW = DesktopSurface("W", "p", Role.WINDOW, "A")
ROOM = DesktopSurface("R", "p", Role.CONTENT, "A")


def test_detached_branch_has_no_fake_parent_or_root_path():
    composer = Location("R", "composer")
    slots = {MAIN: ("W",), composer: ("C",)}
    tree = NodeTree("D", ("W", "R", "C"), slots)
    slots.clear()
    assert tree.unmounted == ("R",)
    assert tree.parent_of("R") is None
    assert tree.parent_of("C") == composer
    assert tree.path_to_root("C") is None
    assert tree.path_to_root("W") == ("W", "D")
    assert tree.descendants_of("D") == ("W",)
    assert tree.descendants_of("R") == ("C",)
    with pytest.raises(TypeError):
        tree.slots[MAIN] = ()


def test_deep_tree_walks_are_iterative():
    nodes = tuple(str(index) for index in range(2000))
    slots = {Location(parent, "next"): (child,) for parent, child in zip(nodes, nodes[1:])}
    tree = NodeTree(nodes[0], nodes[1:][::-1], slots)
    assert tree.path_to_root(nodes[-1]) == nodes[::-1]
    assert tree.descendants_of(nodes[0]) == nodes[1:]


@pytest.mark.parametrize(
    "slots",
    [
        {MAIN: ("D",)},
        {MAIN: ("W", "W")},
        {MAIN: ("W", "R"), TABS: ("R",)},
        {MAIN: ("missing",)},
        {Location("missing", "slot"): ()},
        {Location("W", ""): ("R",)},
        {TABS: ("W",)},
        {TABS: ("R",), Location("R", "back"): ("W",)},
    ],
)
def test_invalid_edges_include_cycles_outside_the_root(slots):
    with pytest.raises(ValueError):
        NodeTree("D", ("W", "R"), slots)


def test_same_identity_different_parents_and_an_empty_instance():
    topology = Topology("D", (A, B), (WINDOW, ROOM), {MAIN: ("W",), TABS: ("R",)})
    assert isinstance(topology.by_id["R"], Surface)
    assert topology.ownership.path_to_root("R") == ("R", "A", "D")
    assert topology.attachment.path_to_root("R") == ("R", "W", "D")
    assert topology.ownership.descendants_of("D") == ("A", "B", "W", "R")
    assert topology.ownership.unmounted == ()
    assert topology.windows_of("B") == ()
    assert topology.ownership.parent_of("B") == Location("D", "instances")
    with pytest.raises(FrozenInstanceError):
        topology.by_id["R"].owner = "B"


@pytest.mark.parametrize(
    "instances, surfaces, slots",
    [
        ((A, replace(B, entry="p")), (), {}),
        ((A, replace(B, id="A")), (), {}),
        ((A,), (replace(ROOM, id="A"),), {}),
        ((A,), (ROOM, ROOM), {}),
        ((A,), (replace(ROOM, owner="missing"),), {}),
        ((A,), (replace(ROOM, publication="q"),), {}),
        ((A,), (replace(ROOM, role="other"),), {}),
        ((A,), (WINDOW,), {}),
        ((A,), (ROOM,), {MAIN: ("R",)}),
        ((A,), (WINDOW, ROOM), {MAIN: ("W",), Location("W", "other"): ("R",)}),
        ((A,), (ROOM,), {Location("R", "tabs"): ()}),
        ((A, B), (WINDOW, replace(ROOM, owner="B", publication="q")), {MAIN: ("W",), TABS: ("R",)}),
        ((A,), (replace(WINDOW, role=Role.SINGLE_WINDOW),), {MAIN: ("W",)}),
        (
            (A,),
            (replace(WINDOW, role=Role.SINGLE_WINDOW), ROOM, replace(ROOM, id="F")),
            {MAIN: ("W",), Location("W", "content"): ("R", "F")},
        ),
    ],
)
def test_invalid_combined_topology(instances, surfaces, slots):
    with pytest.raises(ValueError):
        Topology("D", instances, surfaces, slots)


def test_shared_identity_rejects_missing_reference_or_source():
    with pytest.raises(ValueError):
        Surface("", "p")
    with pytest.raises(ValueError):
        DesktopSurface("R", "", Role.CONTENT, "A")
