"""停机后运行 Core ActionChain 离线压整。"""

import argparse
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from ghrah.legacy.persistence.action_chain_archive_disk import (
    compact_archive_disk,
    verify_archive_backup,
)


def main() -> None:
    """发布核验过的一致备份，打印物理压整前后容量。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    compact = commands.add_parser("compact", help="生成一致备份并执行离线压整")
    compact.add_argument("database", type=Path, help="已停止 Core 的 SQLite 数据库路径")
    compact.add_argument("backup", type=Path, help="用于发布一致备份的全新目录")
    verify = commands.add_parser("verify", help="恢复前核验一致备份")
    verify.add_argument("database", type=Path, help="备份目录中的 SQLite 数据库路径")
    args = parser.parse_args()
    try:
        if args.operation == "verify":
            verify_archive_backup(args.database)
            print(json.dumps({"verified": str(args.database)}, ensure_ascii=False))
        else:
            result = compact_archive_disk(args.database, args.backup)
            print(json.dumps(asdict(result), default=str, ensure_ascii=False))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"ActionChain 离线维护失败：{exc}\n")


if __name__ == "__main__":
    main()
