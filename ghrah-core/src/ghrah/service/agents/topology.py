"""只连接已经核实的 ActionChain 祖先路径，不在展示层补造节点。"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from ghrah.legacy.agents.service.action_chain import init_id
from ghrah.service.agents.views import init_data, node_data

MAX_BRANCHES = 6
ANCESTOR_LIMIT = 192
_RECENT = 12


def topology(
    agent_id: str,
    branches: Sequence[Any],
    paths: Sequence[Sequence[Any]],
) -> dict[str, Any]:
    """按已读取的有界祖先路径抽样，只展示实际遍历到的节点与连接。"""
    occurrences: Counter[str] = Counter()
    children: defaultdict[str, set[str]] = defaultdict(set)
    for path in paths:
        occurrences.update(node.node_id for node in path)
        for child, parent in zip(path, path[1:]):
            children[parent.node_id].add(child.node_id)
    shown: dict[str, Any] = {}
    lanes = []
    for branch, path in zip(branches, paths, strict=True):
        positions = set(range(min(_RECENT, len(path))))
        for index in range(1, len(path)):
            if occurrences[path[index - 1].node_id] == 1 and occurrences[path[index].node_id] > 1:
                positions.add(index)
                positions.add(index - 1)
                break
        if path:
            positions.add(len(path) - 1)
        selected = sorted(positions)
        shown.update((path[index].node_id, path[index]) for index in selected)
        complete = bool(path and path[-1].kind == "root")
        lanes.append(
            {
                "branch_id": branch.branch_id,
                "head_node_id": branch.head_node_id,
                "truncated": bool(path) and not complete,
                "path": [
                    {
                        "node_id": path[index].node_id,
                        "omitted": selected[position + 1] - index - 1
                        if position + 1 < len(selected)
                        else 0,
                    }
                    for position, index in enumerate(selected)
                ]
                + ([{"node_id": init_id(agent_id), "omitted": 0}] if complete else []),
            }
        )
    return {
        "agent_id": agent_id,
        "fork_node_ids": [node_id for node_id in shown if len(children[node_id]) > 1],
        "lanes": lanes,
        "nodes": [node_data(node, agent_id) for node in shown.values()]
        + (
            [init_data(agent_id)]
            if any(
                lane["path"] and lane["path"][-1]["node_id"] == init_id(agent_id) for lane in lanes
            )
            else []
        ),
    }
