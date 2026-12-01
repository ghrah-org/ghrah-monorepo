"""安装与读取内容固定的本地能力包版本。"""

import json
import sqlite3

from .ability_records import AbilityPackage, ToolRef, ToolSpec, encode_tool_json
from .database import transaction
from .errors import CoreError


def require_member(db: sqlite3.Connection, ref: ToolRef) -> None:
    """确认工具成员来自已安装的明确版本。"""
    if (
        db.execute(
            """
        SELECT 1 FROM ability_members WHERE package = ? AND version = ? AND member = ?
    """,
            (ref.package, ref.version, ref.member),
        ).fetchone()
        is None
    ):
        raise CoreError("ABILITY_MEMBER_NOT_FOUND", "能力成员不存在")


class AbilityCatalog:
    """权威目录保存包定义，执行器由受信宿主注入。"""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def install(self, package: AbilityPackage) -> bool:
        """安装本地声明。相同版本的原样重试返回 False。"""
        key = package.package, package.version
        members = sorted(
            (spec.member, spec.description, encode_tool_json(spec.parameters))
            for spec in package.members
        )
        with transaction(self._db) as db:
            existing = db.execute(
                """
                SELECT member, description, parameters FROM ability_members
                WHERE package = ? AND version = ? ORDER BY member
            """,
                key,
            ).fetchall()
            if existing:
                if [tuple(row) for row in existing] != members:
                    raise CoreError("ABILITY_VERSION_CONFLICT", "能力包版本已有不同定义")
                return False
            db.execute("INSERT INTO ability_packages (package, version) VALUES (?, ?)", key)
            db.executemany(
                """
                INSERT INTO ability_members (package, version, member, description, parameters)
                VALUES (?, ?, ?, ?, ?)
            """,
                ((*key, *member) for member in members),
            )
        return True

    def list(self) -> tuple[AbilityPackage, ...]:
        """从持久目录列出全部本地能力包版本和工具。"""
        grouped: dict[tuple[str, str], list[ToolSpec]] = {}
        for row in self._db.execute("""
            SELECT * FROM ability_members ORDER BY package, version, member
        """):
            key = row["package"], row["version"]
            grouped.setdefault(key, []).append(
                ToolSpec(row["member"], row["description"], json.loads(row["parameters"]))
            )
        return tuple(
            AbilityPackage(package, version, tuple(members))
            for (package, version), members in grouped.items()
        )
