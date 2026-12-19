"""读取 Core 目录，验证分组和分页结构并关闭每个调用引用。"""

import json
from dataclasses import dataclass

from ghrah_kernel.kernel_client import KernelClient
from pydantic import TypeAdapter

from ...entity.common import CallContext
from ...entity.template_catalog import AbilitySnapshot, Candidate, Group, Version
from ...entity.template_config import ability_package
from .catalog_rpc import catalog_session

MAX_LIST_PAGES = 1000
_CANDIDATE = TypeAdapter(Candidate)


def _group(raw: dict) -> Group:
    namespace, full = raw["namespace"], raw["full_name"]
    name = raw.get("name")
    if name is None and namespace == full:
        name = namespace
    if not all(
        isinstance(s, str) and s for s in (name, namespace, full)
    ) or full != ability_package(namespace, name):
        raise ValueError("能力包身份无效")
    kind = raw["ability_type"]
    if kind not in ("external", "kernel") or not isinstance(raw["versions"], list):
        raise ValueError("能力包来源或版本无效")
    versions = []
    for item in raw["versions"]:
        key, latest, problem = item["version"], item.get("is_latest", False), item.get("problem")
        if (
            not isinstance(key, str)
            or not key
            or type(latest) is not bool
            or (problem is not None and not isinstance(problem, str))
        ):
            raise ValueError("能力版本无效")
        versions.append(Version(key, latest, problem))
    return Group(
        namespace,
        name,
        full,
        raw.get("title") if isinstance(raw.get("title"), str) else "",
        kind,
        tuple(versions),
    )


@dataclass(frozen=True, slots=True)
class KernelAbilities:
    caller: KernelClient
    target: str

    async def snapshot(self, ctx: CallContext) -> AbilitySnapshot:
        """上游分页必须在限定页数内终止，重复游标和错误回包不能当作空页。"""
        async with catalog_session(
            self.caller, self.target, ["catalog_groups", "catalog_list"], ctx
        ) as session:
            rows = (await session.read("catalog_groups", {}))["groups"]
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("能力分组无效")
            groups = tuple(_group(row) for row in rows)
            if len({g.full_name for g in groups}) != len(groups):
                raise ValueError("重复能力包")
            entries = []
            seen = set()
            query = {}
            for _ in range(MAX_LIST_PAGES):
                data = await session.read("catalog_list", query)
                items, cursor = data["items"], data["next_cursor"]
                if not isinstance(items, list):
                    raise ValueError("成员列表无效")
                for item in items:
                    if not isinstance(item, dict):
                        raise ValueError("成员无效")
                    entries.append(
                        _CANDIDATE.validate_json(
                            json.dumps({"member_source": None, **item}, allow_nan=False),
                            strict=True,
                        )
                    )
                if cursor is None:
                    return AbilitySnapshot(groups, tuple(entries))
                if not isinstance(cursor, dict) or not cursor:
                    raise ValueError("成员游标无效")
                marker = json.dumps(cursor, sort_keys=True, allow_nan=False)
                if marker in seen:
                    raise ValueError("成员游标重复")
                seen.add(marker)
                query = {"cursor": cursor}
            raise ValueError("目录分页超出上限")
