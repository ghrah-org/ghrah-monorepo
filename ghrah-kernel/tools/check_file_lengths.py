# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按物理行数核对内核的生产源码、维护工具和测试文件。"""

from pathlib import Path


def main() -> int:
    """列出超过设计预算的文件，并在超出硬上限时返回失败。"""
    root = Path(__file__).resolve().parents[1]
    checked = over_limit = 0
    for directory, budget, limit in (("src", 400, 600), ("tools", 400, 600), ("tests", 600, 800)):
        for path in sorted((root / directory).rglob("*.py")):
            with path.open(encoding="utf-8") as source:
                lines = sum(1 for _ in source)
            checked += 1
            if lines > limit:
                over_limit += 1
                print(f"超出硬上限 {path.relative_to(root)}，{lines} 行，上限 {limit} 行")
            elif lines > budget:
                print(f"超出设计预算 {path.relative_to(root)}，{lines} 行，预算 {budget} 行")
    print(f"已检查 {checked} 个 Python 文件，{over_limit} 个超过硬上限")
    return int(over_limit != 0)


if __name__ == "__main__":
    raise SystemExit(main())
