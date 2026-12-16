"""将实例成员池的绑定轴投影为默认工具与可执行授权。"""

import hashlib
import re
import sqlite3
from collections.abc import Callable

from ghrah.ability.binding_policy import validate_alias
from ghrah.ability.records import ToolRef, runtime_member_name
from ghrah.ability.system_entries import SYSTEM_ENTRIES
from ghrah.errors import CoreError


def reconcile_instance_bindings(
    db: sqlite3.Connection,
    agent_id: str,
    members: list[dict],
    bind_member: Callable[[str, ToolRef], object],
) -> bool:
    """同步工具名绑定；保留仍在绑定池中的已有别名。"""
    bound: dict[tuple[str, str], tuple[ToolRef, bool]] = {}
    for member in members:
        if member.get("type") == "skill" or not member.get("axes", {}).get("bind"):
            continue
        full = f"{member['namespace']}.{member['name']}"
        ref = ToolRef(full, member["version"], runtime_member_name(full, member["member"]))
        system = any(entry == ref for entry in SYSTEM_ENTRIES)
        bound[(full, ref.member)] = (ref, not system and ref.member != "conversation")
    existing = {
        (row["package"], row["member"]): row
        for row in db.execute(
            "SELECT binding_id, name, package, version, member FROM tool_bindings "
            "WHERE agent_id = ?",
            (agent_id,),
        )
    }
    used = {row["name"] for key, row in existing.items() if key in bound}
    changed = False
    for key, row in existing.items():
        if key not in bound:
            db.execute("DELETE FROM tool_bindings WHERE binding_id = ?", (row["binding_id"],))
            changed = True
            continue
        ref, _ = bound[key]
        current = (row["package"], row["version"], row["member"])
        if current != (ref.package, ref.version, ref.member):
            db.execute(
                "UPDATE tool_bindings SET package = ?, version = ?, member = ? "
                "WHERE binding_id = ?",
                (ref.package, ref.version, ref.member, row["binding_id"]),
            )
            changed = True
    for key, (ref, auto) in bound.items():
        if key in existing or not auto:
            continue
        preferred = ref.member.rsplit(".", 1)[-1]
        qualified = (
            re.sub(r"[^A-Za-z0-9_-]", "_", f"{ref.package}_{ref.member}").strip("_-") or "tool"
        )
        if len(qualified) > 64:
            digest = hashlib.sha1(qualified.encode()).hexdigest()[:8]
            qualified = f"{qualified[:55]}_{digest}"
        name = None
        for base in (preferred, qualified):
            suffix = 1
            while suffix <= len(bound) + 1:
                candidate = base if suffix == 1 else f"{base[:60]}_{suffix}"
                try:
                    validate_alias(candidate, ref)
                except CoreError:
                    suffix += 1
                    continue
                if candidate not in used:
                    name = candidate
                    break
                suffix += 1
            if name is not None:
                break
        if name is None:
            raise CoreError("TOOL_NAME_CONFLICT", "无法为绑定成员派生默认工具名")
        bind_member(name, ref)
        used.add(name)
        changed = True
    return changed
