# SPDX-License-Identifier: Apache-2.0
"""在进程树外按固定间隔采样，保留同一次扫描中各角色的实测值。"""

import json
import os
import sys
import time
from pathlib import Path


def collect(pid: int, skip: int) -> list:
    """按父子关系递归收集 PSS、CPU 时钟滴答、描述符、线程及进程出生时刻。"""
    if pid == skip:
        return []
    root = Path("/proc") / str(pid)
    stat = (root / "stat").read_text().rsplit(")", 1)[1].split()
    pss = next(
        int(line.split()[1])
        for line in (root / "smaps_rollup").read_text().splitlines()
        if line.startswith("Pss:")
    )
    row = [
        pid,
        pss,
        int(stat[11]) + int(stat[12]),
        len(os.listdir(root / "fd")),
        int(stat[17]),
        int(stat[19]),
    ]
    rows = [row]
    children = set()
    for task in (root / "task").iterdir():
        try:
            children.update((task / "children").read_text().split())
        except FileNotFoundError:
            pass
    for child in sorted(children):
        rows.extend(collect(int(child), skip))
    return rows


if __name__ == "__main__":
    group = int(sys.argv[1])
    out = Path(sys.argv[2])
    with (out / "samples.jsonl").open("x") as f:
        while os.getppid() == group and not (out / "finish").exists():
            start = time.monotonic_ns()
            rows = collect(group, os.getpid())
            print(json.dumps([start, time.monotonic_ns() - start, rows]), file=f, flush=True)
            time.sleep(max(0, 0.25 - (time.monotonic_ns() - start) / 1e9))
