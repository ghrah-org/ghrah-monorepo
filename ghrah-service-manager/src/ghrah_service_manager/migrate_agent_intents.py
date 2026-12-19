# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0


"""显式迁移已确认来源、停机后单独复制的无版本运行意图库。"""

import argparse
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .agent_intents import FILE, LOCK_FILE, _existing_file, _identify, open_agent_intents
from .instance_lock import instance_lock


def migrate_copy(directory: Path) -> int:
    """在副本目录保留原样备份，校验全部身份后原子替换副本。"""
    source = directory / FILE
    backup = directory / (FILE + ".bak")
    with instance_lock(directory / LOCK_FILE, "运行意图库正在使用"):
        if not _existing_file(source) or any(
            (directory / (FILE + suffix)).exists() for suffix in ("-journal", "-wal", "-shm")
        ):
            raise ValueError("请提供停机后完整的独立数据库副本")
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if _identify(db) != "legacy":
                raise ValueError("只允许迁移已确认的无版本运行意图库")
            rows = db.execute(
                "SELECT project_id, agent_id FROM running ORDER BY project_id, agent_id"
            ).fetchall()
        with source.open("rb") as original, backup.open("xb") as output:
            shutil.copyfileobj(original, output)
            output.flush()
            os.fsync(output.fileno())
        with TemporaryDirectory(dir=directory) as staging:
            target = Path(staging)
            with open_agent_intents(target) as intents:
                for project, agent in rows:
                    intents.set_running({"project_id": project, "agent_id": agent}, True)
            with open_agent_intents(target) as verified:
                if [(item["project_id"], item["agent_id"]) for item in verified.running()] != rows:
                    raise ValueError("迁移前后运行意图不一致")
            os.replace(target / FILE, source)
        return len(rows)


def main() -> int:
    """仅接受操作者明确指定的旧库副本目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copy-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        count = migrate_copy(args.copy_dir)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"迁移失败，{exc}\n")
    print(f"已迁移并核对 {count} 条运行意图，原副本备份为 {FILE}.bak")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
