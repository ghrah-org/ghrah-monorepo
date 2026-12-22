"""安装与读取内容固定的本地能力包版本。"""

import json
import sqlite3

from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec, encode_tool_json
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.database import transaction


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

    def host_enabled(
        self, principal: str, contract: str, package: str = "", version: str = ""
    ) -> bool:
        """受托宿主默认启用，精确包版本的副作用默认关闭。"""
        row = self._db.execute(
            "SELECT enabled FROM ability_host_settings "
            "WHERE (principal, contract, package, version) = (?, ?, ?, ?)",
            (principal, contract, package, version),
        ).fetchone()
        return bool(row[0]) if row else not package

    def set_host_enabled(
        self, principal: str, contract: str, package: str, version: str, enabled: bool
    ) -> bool:
        """保存宿主开关或不可变包版本的副作用许可，保留 Agent 既有绑定。"""
        with transaction(self._db) as db:
            if self.host_enabled(principal, contract, package, version) == enabled:
                return False
            db.execute(
                "INSERT INTO ability_host_settings VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(principal, contract, package, version) "
                "DO UPDATE SET enabled = excluded.enabled",
                (principal, contract, package, version, enabled),
            )
        return True

    def has_member(self, ref: ToolRef) -> bool:
        """报告这个精确成员是否已写入权威目录。"""
        return (
            self._db.execute(
                "SELECT 1 FROM ability_members WHERE (package, version, member) = (?, ?, ?)",
                (ref.package, ref.version, ref.member),
            ).fetchone()
            is not None
        )

    def tool_spec(self, ref: ToolRef) -> ToolSpec | None:
        """读取精确成员已登记的工具描述与参数。"""
        row = self._db.execute(
            "SELECT description, parameters FROM ability_members "
            "WHERE (package, version, member) = (?, ?, ?)",
            (ref.package, ref.version, ref.member),
        ).fetchone()
        if row is None:
            return None
        return ToolSpec(ref.member, row["description"], json.loads(row["parameters"]))

    def install(
        self,
        package: AbilityPackage,
        *,
        digest: str | None = None,
        previously_omitted: tuple[str, ...] = (),
    ) -> bool:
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
                previous = self.version_digest(*key)
                records = [tuple(row) for row in existing]
                if records != members:
                    # 仅补登记声明中早已存在但之前未投影到授权目录的成员。
                    omitted = [item for item in members if item[0] in previously_omitted]
                    if (
                        digest is None
                        or previous != digest
                        or not omitted
                        or records
                        != [item for item in members if item[0] not in previously_omitted]
                    ):
                        raise CoreError("ABILITY_VERSION_CONFLICT", "能力包版本已有不同定义")
                    self._insert_members(db, key, omitted)
                    return True
                if digest is not None and previous not in (None, digest):
                    raise CoreError("ABILITY_VERSION_CONFLICT", "能力安装摘要已改变")
                if digest is not None and previous is None:
                    db.execute(
                        "UPDATE ability_packages SET definition_digest = ? "
                        "WHERE (package, version) = (?, ?)",
                        (digest, *key),
                    )
                    return True
                return False
            db.execute(
                "INSERT INTO ability_packages (package, version, definition_digest) "
                "VALUES (?, ?, ?)",
                (*key, digest),
            )
            self._insert_members(db, key, members)
        return True

    def has_version(self, package: str, version: str) -> bool:
        """检查版本是否已经登记，包括早期未记录摘要的目录行。"""
        return (
            self._db.execute(
                "SELECT 1 FROM ability_packages WHERE (package, version) = (?, ?)",
                (package, version),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _insert_members(
        db: sqlite3.Connection, key: tuple[str, str], members: list[tuple[str, str, str]]
    ) -> None:
        db.executemany(
            """
            INSERT INTO ability_members (package, version, member, description, parameters)
            VALUES (?, ?, ?, ?, ?)
            """,
            ((*key, *member) for member in members),
        )

    def version_digest(self, package: str, version: str) -> str | None:
        """读取已用于授权的版本摘要。"""
        row = self._db.execute(
            "SELECT definition_digest FROM ability_packages WHERE (package, version) = (?, ?)",
            (package, version),
        ).fetchone()
        return row[0] if row is not None else None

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

    def member_page(self, after: ToolRef | None, limit: int) -> tuple[tuple[ToolRef, str], ...]:
        """从同一目录有界读取成员标识及描述，供配置界面选择。"""
        key = (after.package, after.version, after.member) if after else ("", "", "")
        rows = self._db.execute(
            """
            SELECT package, version, member, description FROM ability_members
            WHERE (package, version, member) > (?, ?, ?)
            ORDER BY package, version, member LIMIT ?
            """,
            (*key, limit),
        )
        return tuple((ToolRef(*row[:3]), row["description"]) for row in rows)
