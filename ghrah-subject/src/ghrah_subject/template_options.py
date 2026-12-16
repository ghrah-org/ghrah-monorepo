"""经由 Core 目录生成 Subject 的模板成员选项读面。"""

from __future__ import annotations

from typing import Any

from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault, ProviderResult

ACTION = "template_member_options"
FORMAT = "ghrah.agent-template-member-options.v1"
PAGE_GROUPS = 20
MAX_LIST_PAGES = 1000


def _unavailable(message: str, cause: BaseException | None = None) -> ProviderFault:
    fault = ProviderFault("PROVIDER_UNAVAILABLE", message, effect="NO_EFFECT")
    if cause is not None:
        fault.__cause__ = cause
    return fault


async def _read(
    caller: KernelClient,
    handle: Any,
    action: str,
    arguments: dict[str, Any],
    context: ProviderContext,
) -> Any:
    """执行一次受截止时间约束的目录读取并检查传输回执。"""
    invocation = await caller.invoke(handle, action, arguments, deadline=context.deadline)
    try:
        result = await caller.wait(invocation)
    finally:
        await caller.close(invocation)
    if result.error is not None and result.error.code == "INVALID_ARGUMENT":
        raise ProviderFault("INVALID_ARGUMENT", result.error.message, effect="NO_EFFECT")
    if result.error is not None or result.delivery_status != "DELIVERED":
        raise _unavailable("Core 能力目录暂不可用")
    return result.value


def _candidates(entries: list[Any]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """把 Core 的候选成员投影成展示对象，并按所属包和版本索引。"""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    seen: dict[tuple[str, str], set[str]] = {}
    for entry in entries:
        if not (
            isinstance(entry, dict)
            and all(
                isinstance(entry.get(key), str)
                for key in ("package", "version", "member", "description")
            )
            and entry.get("kind") in ("operation", "skill")
        ):
            raise _unavailable("Core 能力成员格式无效")
        full = entry["package"] + "." + entry["member"]
        member_type = "mcp" if entry.get("member_source") == "mcp" else entry["kind"]
        group_key = (entry["package"], entry["version"])
        bucket = grouped.setdefault(group_key, [])
        # Core 可能从多个运行态来源报告同一成员；目录记录不是模板成员，身份以全名为准。
        names = seen.setdefault(group_key, set())
        if full in names:
            continue
        names.add(full)
        bucket.append(
            {
                "key": entry["member"],
                "member": full,
                "type": member_type,
                "description": entry["description"],
            }
        )
    for members in grouped.values():
        members.sort(key=lambda item: (item["type"], item["key"]))
    return grouped


def _versions(
    raw_group: dict[str, Any], full_name: str, grouped: dict[tuple[str, str], list[dict[str, Any]]]
) -> tuple[list[dict[str, Any]], str]:
    """组装一个能力包的版本节点；不可用版本保留目录中的问题说明。"""
    raw_versions = raw_group.get("versions", [])
    if not isinstance(raw_versions, list) or any(not isinstance(raw, dict) for raw in raw_versions):
        raise _unavailable("Core 能力版本格式无效")
    versions: list[dict[str, Any]] = []
    if raw_group.get("ability_type") == "kernel":
        entries: list[dict[str, Any]] = []
        problems: list[str] = []
        healthy = False
        for raw in raw_versions:
            version = raw.get("version")
            if not isinstance(version, str):
                raise _unavailable("Core 能力版本格式无效")
            entries.extend(grouped.get((full_name, version), []))
            if raw.get("origin") == "builtin" and raw.get("problem") is None:
                healthy = True
            elif isinstance(raw.get("problem"), str):
                problems.append(raw["problem"])
        kernel_members = {
            item["member"]: item for item in entries if item["member"].startswith(full_name + ".")
        }
        entries = sorted(kernel_members.values(), key=lambda item: (item["type"], item["key"]))
        if not entries:
            problem: str | None = "没有可申请的成员"
        elif not healthy:
            problem = problems[0] if problems else "能力包暂不可用"
        else:
            problem = None
        versions.append(
            {
                "key": "builtin",
                "label": "发行版内置",
                "recorded_version": None,
                "is_latest": True,
                "selectable": problem is None,
                "problem": problem,
                "operations": [item for item in entries if item["type"] != "skill"],
                "skills": [item for item in entries if item["type"] == "skill"],
            }
        )
        return versions, "kernel"
    for raw in raw_versions:
        version = raw.get("version")
        if not isinstance(version, str) or not version:
            raise _unavailable("Core 能力版本格式无效")
        entries = grouped.get((full_name, version), [])
        problem = raw.get("problem") if isinstance(raw.get("problem"), str) else None
        if problem is None and not entries:
            problem = "这个版本没有可申请的成员"
        versions.append(
            {
                "key": version,
                "label": version,
                "recorded_version": version,
                "is_latest": raw.get("is_latest") is True,
                "selectable": problem is None and bool(entries),
                "problem": problem,
                "operations": [item for item in entries if item["type"] != "skill"],
                "skills": [item for item in entries if item["type"] == "skill"],
            }
        )
    versions.sort(key=lambda item: (not item["is_latest"], item["key"]))
    return versions, "external"


def _package(
    raw: dict[str, Any], grouped: dict[tuple[str, str], list[dict[str, Any]]]
) -> dict[str, Any]:
    """把一个 Core 分组投影为稳定的 Subject 展示包。"""
    namespace, name, full_name = raw.get("namespace"), raw.get("name"), raw.get("full_name")
    if not all(isinstance(value, str) and value for value in (namespace, name, full_name)):
        raise _unavailable("Core 能力包格式无效")
    if full_name != namespace + "." + name:
        raise _unavailable("Core 能力包身份不一致")
    versions, ability_type = _versions(raw, full_name, grouped)
    return {
        "namespace": namespace,
        "name": name,
        "full_name": full_name,
        "title": raw.get("title") if isinstance(raw.get("title"), str) else "",
        "ability_type": ability_type,
        "versions": versions,
    }


async def read_member_options(
    caller: KernelClient, target: str, context: ProviderContext, arguments: dict
) -> ProviderResult:
    """分页返回可选择的包、版本和成员，由 Subject 代理 Core 目录读取。"""
    if not isinstance(arguments, dict) or not arguments.keys() <= {"cursor"}:
        raise ProviderFault("INVALID_ARGUMENT", "成员选项查询参数无效", effect="NO_EFFECT")
    cursor = arguments.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or not cursor):
        raise ProviderFault("INVALID_ARGUMENT", "成员选项分页游标无效", effect="NO_EFFECT")
    try:
        handle = await caller.open(target, actions=["catalog_groups", "catalog_list"])
        try:
            groups_data = await _read(caller, handle, "catalog_groups", {}, context)
            entries: list[Any] = []
            after: Any = None
            seen: set[str] = set()
            for _ in range(MAX_LIST_PAGES):
                query = {} if after is None else {"cursor": after}
                data = await _read(caller, handle, "catalog_list", query, context)
                if not isinstance(data, dict) or not isinstance(data.get("items"), list):
                    raise _unavailable("Core 能力目录回应格式无效")
                entries.extend(data["items"])
                next_cursor = data.get("next_cursor")
                if next_cursor is None:
                    break
                if not isinstance(next_cursor, dict):
                    raise _unavailable("Core 能力目录分页格式无效")
                marker = repr(sorted(next_cursor.items()))
                if marker in seen:
                    raise _unavailable("Core 能力目录分页游标重复")
                seen.add(marker)
                after = next_cursor
            else:
                raise _unavailable("Core 能力目录分页超出上限")
        finally:
            await caller.close(handle)
    except ProviderFault:
        raise
    except (RemoteError, OSError, TypeError, ValueError) as exc:
        raise _unavailable("Core 能力目录暂不可用", exc) from exc
    if not isinstance(groups_data, dict) or not isinstance(groups_data.get("groups"), list):
        raise _unavailable("Core 能力包目录回应格式无效")
    if any(not isinstance(raw, dict) for raw in groups_data["groups"]):
        raise _unavailable("Core 能力包目录格式无效")
    grouped = _candidates(entries)
    packages = [_package(raw, grouped) for raw in groups_data["groups"]]
    packages.sort(key=lambda item: (item["ability_type"] != "kernel", item["full_name"]))
    if cursor is not None:
        packages = [item for item in packages if item["full_name"] > cursor]
    selected = packages[:PAGE_GROUPS]
    return ProviderResult(
        {
            "format": FORMAT,
            "items": selected,
            "next_cursor": selected[-1]["full_name"] if len(packages) > PAGE_GROUPS else None,
        },
        "NO_EFFECT",
    )
