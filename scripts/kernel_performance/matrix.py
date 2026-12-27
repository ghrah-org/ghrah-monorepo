# SPDX-License-Identifier: Apache-2.0
"""按配置交替执行同机配对，不重用数据根，不改动原始回执。"""

import argparse
import asyncio
import json
import os
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


async def _one(root, config, group, stage, index, name, case, side):
    tree = root / "installed" / (side + "-" + case["profile"]) / "current"
    work = group / f"{stage}-{index}-{name}-{side}"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("GHRAH_", "UV_", "PYTHON")) and k != "VIRTUAL_ENV"
    }
    command = [
        "taskset",
        "-c",
        case["cpu"],
        str(tree / "env/.venv/bin/python"),
        "-IB",
        str(HERE / "run.py"),
        str(tree),
        str(config),
        str(work),
        name,
        side,
        stage,
    ]
    with work.with_suffix(".log").open("xb") as log:
        p = await asyncio.create_subprocess_exec(*command, env=env, stderr=log, stdout=log)
        rc = await p.wait()
    print(time.time(), work.name, rc, os.getloadavg(), flush=True)
    return rc


async def _main(args):
    config = json.loads(args.config.read_bytes())
    root = args.config.resolve().parent
    group = root / args.batch
    group.mkdir()
    for stage in args.stages:
        selected = [(k, v) for k, v in config["cases"].items() if stage in v]
        assert selected
        for index in range(config.get("rounds", {}).get(stage, 2)):
            jobs = [
                _one(
                    root,
                    args.config,
                    group,
                    stage,
                    index,
                    k,
                    v,
                    ("python", "rust")[(index + index // 2 + i) % 2],
                )
                for i, (k, v) in enumerate(selected)
            ]
            if any(await asyncio.gather(*jobs)):
                raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("batch")
    parser.add_argument("stages", nargs="+")
    asyncio.run(_main(parser.parse_args()))
