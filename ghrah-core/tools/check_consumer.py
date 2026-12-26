# SPDX-License-Identifier: Apache-2.0
"""核对下游 Python 静态导入，列出尚未纳入公开兼容范围的依赖。"""

import argparse
import ast
import json
from pathlib import Path

CONTRACT = Path(__file__).resolve().parents[1] / "src/ghrah/contracts/python-api-v1.json"


def imports(source: Path) -> dict[str, list[str]]:
    """按模块归并显式导入，保留别名前的名称，拒绝无法确定边界的星号。"""
    entries: dict[str, set[str]] = {}
    for path in source.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.ImportFrom) and not node.level and node.module:
                if node.module == "ghrah" or node.module.startswith("ghrah."):
                    for item in node.names:
                        if item.name == "*":
                            raise ValueError(f"{path} 包含星号导入")
                        entries.setdefault(node.module, set()).add(item.name)
            elif isinstance(node, ast.Import):
                for item in node.names:
                    if item.name.startswith("ghrah."):
                        module, _, name = item.name.rpartition(".")
                        entries.setdefault(module, set()).add(name)
    if not entries:
        raise ValueError("没有找到 Core 导入，请核对消费端源码目录")
    return {key: sorted(names) for key, names in sorted(entries.items())}


def main() -> None:
    """只读核对实际消费范围，新增符号需先确认其兼容承诺。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    actual = imports(parser.parse_args().source)
    known = json.loads(CONTRACT.read_bytes())["modules"]
    for key, names in actual.items():
        if missing := set(names).difference(known.get(key, [])):
            raise ValueError(f"{key} 尚未承诺兼容 {sorted(missing)}")
    print(len(actual), "个模块", sum(map(len, actual.values())), "个名称")


if __name__ == "__main__":
    main()
