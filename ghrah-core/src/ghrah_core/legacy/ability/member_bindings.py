"""从实例成员池派生可用的工具别名，不保留第二份绑定事实。"""

import hashlib
import re
from collections.abc import Mapping, Sequence

from ghrah_core.legacy.ability.binding_policy import validate_alias
from ghrah_core.legacy.ability.records import ToolRef, runtime_member_name
from ghrah_core.legacy.ability.system_entries import SYSTEM_ENTRIES
from ghrah_core.legacy.errors import CoreError


def member_package(entry: Mapping) -> str:
    """从实例成员记录还原完整能力包名。"""
    namespace, name = entry.get("namespace", ""), entry.get("name", "")
    return f"{namespace}.{name}" if namespace and name else namespace or name


def member_label(entry: Mapping) -> str:
    """生成用于显式报错的成员版本标识。"""
    package = member_package(entry)
    version = entry.get("version")
    label = version if isinstance(version, str) and version else "缺失版本"
    member = entry.get("member", "未知成员")
    return f"{package}@{label}/{member}"


def bound_member_ref(entry: Mapping) -> ToolRef:
    """把已绑定成员记录转换成运行时精确引用。"""
    package = member_package(entry)
    version = entry.get("version")
    if not isinstance(version, str) or not version:
        raise CoreError(
            "BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{member_label(entry)}（缺少有效版本）"
        )
    try:
        return ToolRef(package, version, runtime_member_name(package, entry["member"]))
    except (CoreError, KeyError, TypeError) as exc:
        raise CoreError(
            "BOUND_MEMBER_MISSING", f"绑定的能力成员缺失：{member_label(entry)}（成员标识无效）"
        ) from exc


def is_member_bound(entry: Mapping) -> bool:
    """直接读取成员 axes，绑定状态不来自其他表或缓存。"""
    axes = entry.get("axes")
    return isinstance(axes, Mapping) and axes.get("bind") is True


def _tool_candidate(ref: ToolRef) -> bool:
    return ref not in SYSTEM_ENTRIES and ref.member != "conversation"


def derived_aliases(refs: Sequence[ToolRef]) -> dict[ToolRef, str]:
    """为绑定工具派生互不冲突的默认模型名。"""
    result: dict[ToolRef, str] = {}
    used: set[str] = set()
    ordered = sorted(refs, key=lambda item: (item.package, item.version, item.member))
    for ref in ordered:
        if not _tool_candidate(ref):
            continue
        preferred = ref.member.rsplit(".", 1)[-1]
        qualified = re.sub(r"[^A-Za-z0-9_-]", "_", f"{ref.package}_{ref.member}").strip("_-")
        if not qualified:
            qualified = "tool"
        if len(qualified) > 64:
            qualified = f"{qualified[:55]}_{hashlib.sha1(qualified.encode()).hexdigest()[:8]}"
        chosen = None
        for base in (preferred, qualified):
            suffix = 1
            while True:
                name = base if suffix == 1 else f"{base[:60]}_{suffix}"
                if name not in used:
                    try:
                        validate_alias(name, ref)
                    except CoreError:
                        pass
                    else:
                        chosen = name
                        break
                suffix += 1
                if suffix > len(ordered) + 1:
                    break
            if chosen is not None:
                break
        if chosen is None:
            raise CoreError("TOOL_NAME_CONFLICT", "无法为绑定工具派生默认名称")
        used.add(chosen)
        result[ref] = chosen
    return result


def stable_binding_id(agent_id: str, ref: ToolRef, alias: str) -> str:
    """为未显式记录身份的派生绑定生成稳定标识。"""
    key = f"{agent_id}:{ref.package}@{ref.version}/{ref.member}:{alias}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _derived_tool(agent_id: str, ref: ToolRef, all_refs: Sequence[ToolRef]) -> dict[str, dict]:
    """为没有显式别名的绑定成员派生稳定工具名与绑定标识。"""
    names = derived_aliases(tuple(all_refs) or (ref,))
    if ref not in names:
        return {}
    alias = names[ref]
    return {
        alias: {
            "id": stable_binding_id(agent_id, ref, alias),
            "default": True,
        }
    }


def materialize_tools(agent_id: str, entry: dict, all_refs: Sequence[ToolRef]) -> dict[str, dict]:
    """取得可写别名表；首次写入前先固化该成员自动派生的工具名。"""
    axes = entry.setdefault("axes", {})
    existing = axes.get("tools")
    if not isinstance(existing, dict) or not existing:
        existing = {}
        if is_member_bound(entry):
            ref = bound_member_ref(entry)
            if _tool_candidate(ref):
                existing.update(_derived_tool(agent_id, ref, all_refs))
        axes["tools"] = existing
    return existing


def effective_tools(agent_id: str, entry: dict, all_refs: Sequence[ToolRef]) -> dict[str, dict]:
    """读取绑定成员的模型工具名；绑定即声明，显式别名只决定名字。"""
    if not is_member_bound(entry):
        return {}
    ref = bound_member_ref(entry)
    if not _tool_candidate(ref):
        return {}
    axes = entry.get("axes") or {}
    existing = axes.get("tools")
    tools = (
        {
            name: dict(meta)
            for name, meta in existing.items()
            if isinstance(name, str) and isinstance(meta, dict)
        }
        if isinstance(existing, dict)
        else {}
    )
    return tools or _derived_tool(agent_id, ref, all_refs)
