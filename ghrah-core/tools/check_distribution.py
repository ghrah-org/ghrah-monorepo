# SPDX-License-Identifier: Apache-2.0
"""由发行组合验收显式传入清单，不要求 Core 工程包含任何发行版。"""

import argparse
import tomllib
from pathlib import Path

import yaml


def main() -> None:
    """核对主版 Agent 绑定、历史查询声明和能力 Web 选型。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    data = tomllib.loads(args.manifest.read_text(encoding="utf-8"))
    root = Path(__file__).resolve().parents[1]
    service = tomllib.loads((root / "core-abilities.toml").read_text(encoding="utf-8"))
    binding = data["services"][service["id"]]["bindings"]["agent"]
    docs = root / "protocol/core-abilities/agent"
    for action in service["schemes"]["agent"]["actions"]:
        if not action.startswith("agent_history_"):
            continue
        doc = yaml.safe_load((docs / f"{action}.yaml").read_bytes())
        if binding["scheme"] != doc["scheme"] or binding["path"] not in doc["preconditions"][0]:
            raise ValueError(f"{action} 与主发行版绑定不符")
    if data.get("kind") == "package-distribution" and "core-ability-web" not in data["members"]:
        raise ValueError("主发行版缺少能力界面")
    print("主发行版绑定已核对", binding["path"])


if __name__ == "__main__":
    main()
