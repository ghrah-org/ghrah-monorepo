"""从目录快照生成端点名称和可申请成员，目录本身不授予权限。"""

import json
import re
from dataclasses import dataclass

from ...entity.common import CallContext, SubjectError
from ...entity.template_catalog import (
    FORMAT,
    AbilitySnapshot,
    EndpointPage,
    OptionMember,
    OptionPage,
    OptionVersion,
    Package,
)
from ...entity.template_config import is_endpoint_name
from .ports import AbilityReader, EndpointReader

PAGE_GROUPS = 20


def _version_order(item: OptionVersion) -> tuple[tuple[int, int, str], ...]:
    # 数字段先比较有效位数，避免把上游任意长度的版本号转成整数。
    parts = []
    for token in re.findall(r"[0-9]+|[A-Za-z]+", item.key):
        if token.isdigit():
            digits = token.lstrip("0")
            parts.append((0, len(digits), digits))
        else:
            parts.append((1, 0, token))
    return tuple(parts)


def _packages(snapshot: AbilitySnapshot) -> list[Package]:
    groups: dict[tuple[str, str], dict[str, OptionMember]] = {}
    for entry in snapshot.entries:
        full = entry.package + "." + entry.member
        kind = "mcp" if entry.member_source == "mcp" else entry.kind
        members = groups.setdefault((entry.package, entry.version), {})
        members.setdefault(full, OptionMember(entry.member, full, kind, entry.description))
    packages = []
    for group in snapshot.groups:
        versions = []
        for source in group.versions:
            key = source.version
            entries = sorted(
                groups.get((group.full_name, key), {}).values(),
                key=lambda item: (item.type, item.key),
            )
            problem = source.problem
            if problem is None and not entries:
                problem = "这个版本没有可申请的成员"
            versions.append(
                OptionVersion(
                    key,
                    key,
                    key,
                    source.is_latest,
                    problem is None and bool(entries),
                    problem,
                    tuple(m for m in entries if m.type != "skill"),
                    tuple(m for m in entries if m.type == "skill"),
                )
            )
        if group.ability_type == "kernel":
            versions.sort(key=_version_order, reverse=True)
        else:
            versions.sort(key=lambda v: (not v.is_latest, v.key))
        packages.append(
            Package(
                group.namespace,
                group.name,
                group.full_name,
                group.title,
                group.ability_type,
                tuple(versions),
            )
        )
    return sorted(packages, key=lambda p: (p.ability_type != "kernel", p.full_name))


@dataclass(frozen=True, slots=True)
class TemplateCatalog:
    endpoints_reader: EndpointReader
    abilities: AbilityReader | None

    async def endpoints(self, ctx: CallContext, cursor: str | None) -> EndpointPage:
        """支持本地完整目录和远程已分页目录，不越过上游游标。"""
        if cursor is not None and not is_endpoint_name(cursor):
            raise SubjectError("INVALID_ARGUMENT", "端点目录的分页参数无效")
        page = await self.endpoints_reader.names(ctx, cursor)
        names = sorted(
            {name for name in page.items if is_endpoint_name(name) and name > (cursor or "")}
        )
        if page.next_cursor is not None and (not names or page.next_cursor != names[-1]):
            raise SubjectError("PROVIDER_UNAVAILABLE", "端点目录分页无效")
        remaining = 38000
        for index, name in enumerate(names):
            remaining -= len(json.dumps({"name": name}, ensure_ascii=False).encode())
            if index == 64 or remaining < 0:
                return EndpointPage(tuple(names[:index]), names[index - 1])
        return EndpointPage(tuple(names), page.next_cursor)

    async def member_options(self, ctx: CallContext, cursor: str | None) -> OptionPage:
        """按包分页，保留内核版本和不可选原因。"""
        if cursor is not None and not cursor:
            raise SubjectError("INVALID_ARGUMENT", "成员选项分页游标无效")
        if self.abilities is None:
            raise SubjectError("PROVIDER_UNAVAILABLE", "能力和模板目录暂不可用")
        packages = _packages(await self.abilities.snapshot(ctx))
        if cursor is not None:
            for index, item in enumerate(packages):
                if item.full_name == cursor:
                    packages = packages[index + 1 :]
                    break
            else:
                raise SubjectError("INVALID_ARGUMENT", "成员选项分页游标已失效")
        items = tuple(packages[:PAGE_GROUPS])
        return OptionPage(
            FORMAT, items, items[-1].full_name if len(packages) > PAGE_GROUPS else None
        )
