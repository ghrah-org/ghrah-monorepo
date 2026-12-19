import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from ghrah_kernel.kernel_client import CallResult
from ghrah_subject.bootstrap.composition import compose_templates
from ghrah_subject.bootstrap.provider_host import invoke_template
from ghrah_subject.entity.common import CallContext, SubjectError
from ghrah_subject.entity.template_catalog import FORMAT

CONTEXT = CallContext("observer", "agent-templates", None, None)


async def read_member_options(caller, target, ctx, arguments):
    dispatcher = compose_templates(
        None, caller, database=None, agentconf=None, formats=None, abilities=target
    )
    return await invoke_template(dispatcher, ctx, "template_member_options", arguments)


def _entry(package: str, version: str, member: str, kind: str, source: str = "builtin"):
    """贴合 Core catalog_list 的真实条目：候选来自成员运行态，不含包级 ability_type。"""
    return {
        "package": package,
        "version": version,
        "member": member,
        "description": f"{member} 说明",
        "kind": kind,
        "member_source": source,
        "problem": None,
    }


@dataclass
class FakeCaller:
    groups: list[dict[str, Any]]
    entries: list[dict[str, Any]]
    failure: str | None = None
    opened: list[tuple[str, list[str]]] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)

    async def open(
        self, path: str, *, base: str | None = None, actions: list[str] | None = None
    ) -> str:
        assert path == "/core/abilities"
        self.opened.append((path, list(actions or [])))
        return "catalog-handle"

    async def invoke(
        self, handle: str, action: str, arguments: Any, *, deadline: float | None = None
    ) -> str:
        assert handle == "catalog-handle"
        self.calls.append((action, arguments))
        return f"{action}:{len(self.calls)}"

    async def wait(self, invocation: str, *, timeout_ms: int = 2000) -> CallResult:
        action, _, number = invocation.partition(":")
        arguments = self.calls[int(number) - 1][1]
        if self.failure == action:
            from ghrah_kernel.protocol import ErrorRecord

            return CallResult(
                invocation,
                "SETTLED",
                "DISPATCHED",
                "NO_EFFECT",
                None,
                ErrorRecord("PROVIDER_UNAVAILABLE", "目录离线"),
                "DELIVERED",
            )
        if action == "catalog_groups":
            value = {"groups": self.groups}
        else:
            cursor = arguments.get("cursor")
            start = 0 if cursor is None else cursor["index"]
            page = self.entries[start : start + 2]
            end = start + len(page)
            value = {
                "items": page,
                "next_cursor": {"index": end} if end < len(self.entries) else None,
            }
        return CallResult(
            invocation, "SETTLED", "DISPATCHED", "NO_EFFECT", value, None, "DELIVERED"
        )

    async def close(self, reference: str) -> dict:
        self.closed.append(reference)
        return {}


def test_projects_kernel_external_mcp_and_unavailable_versions():
    groups = [
        {
            "namespace": "ghrah",
            "name": "core",
            "full_name": "ghrah.core",
            "title": "核心",
            "ability_type": "kernel",
            "versions": [
                {"version": "0.1.0", "origin": "builtin", "problem": None, "is_latest": False},
            ],
        },
        {
            "namespace": "demo",
            "name": "report",
            "full_name": "demo.report",
            "title": "报告",
            "ability_type": "external",
            "versions": [
                {"version": "1.0.0", "origin": "external", "problem": None, "is_latest": False},
                {
                    "version": "2.0.0",
                    "origin": "external",
                    "problem": "宿主版本不兼容",
                    "is_latest": True,
                },
            ],
        },
    ]
    entries = [
        _entry("ghrah.core", "0.1.0", "end_task", "operation"),
        _entry("demo.report", "1.0.0", "fetch", "operation", "mcp"),
        _entry("demo.report", "1.0.0", "guide", "skill", "external"),
        _entry("demo.report", "1.0.0", "write", "operation", "external"),
        _entry("demo.report", "2.0.0", "future", "operation", "external"),
    ]
    caller = FakeCaller(groups, entries)
    response = asyncio.run(read_member_options(caller, "/core/abilities", CONTEXT, {}))
    assert response.reported_effect == "NO_EFFECT"
    result = response.value
    assert result["format"] == FORMAT
    assert result["next_cursor"] is None
    assert caller.opened == [("/core/abilities", ["catalog_groups", "catalog_list"])]
    assert [action for action, _ in caller.calls] == [
        "catalog_groups",
        "catalog_list",
        "catalog_list",
        "catalog_list",
    ]
    assert caller.calls[1][1] == {}
    assert caller.calls[2][1] == {"cursor": {"index": 2}}
    assert caller.calls[3][1] == {"cursor": {"index": 4}}
    assert caller.closed == [
        "catalog_groups:1",
        "catalog_list:2",
        "catalog_list:3",
        "catalog_list:4",
        "catalog-handle",
    ]

    kernel, report = result["items"]
    assert kernel["ability_type"] == "kernel"
    assert kernel["versions"] == [
        {
            "key": "0.1.0",
            "label": "0.1.0",
            "recorded_version": "0.1.0",
            "is_latest": False,
            "selectable": True,
            "problem": None,
            "operations": [
                {
                    "key": "end_task",
                    "member": "ghrah.core.end_task",
                    "type": "operation",
                    "description": "end_task 说明",
                }
            ],
            "skills": [],
        }
    ]
    assert report["ability_type"] == "external"
    latest, stable = report["versions"]
    assert (latest["key"], latest["is_latest"], latest["selectable"], latest["problem"]) == (
        "2.0.0",
        True,
        False,
        "宿主版本不兼容",
    )
    assert [(row["key"], row["type"]) for row in stable["operations"]] == [
        ("fetch", "mcp"),
        ("write", "operation"),
    ]
    assert [row["key"] for row in stable["skills"]] == ["guide"]
    assert stable["recorded_version"] == "1.0.0"


def test_projects_all_kernel_versions_in_descending_version_order():
    versions = ["0.1.0", "0.3.0", "0.4.0", "0.2.0"]
    groups = [
        {
            "namespace": "ghrah",
            "name": "core",
            "full_name": "ghrah.core",
            "title": "核心",
            "ability_type": "kernel",
            "versions": [
                {"version": version, "origin": "builtin", "problem": None, "is_latest": False}
                for version in versions
            ],
        }
    ]
    entries = [
        _entry("ghrah.core", "0.1.0", "end_task", "operation"),
        _entry("ghrah.core", "0.2.0", "execute_tool", "operation"),
        _entry("ghrah.core", "0.3.0", "run_script", "operation"),
        _entry("ghrah.core", "0.4.0", "bind_member", "operation"),
        _entry("ghrah.core", "0.4.0", "unbind_member", "operation"),
    ]
    result = asyncio.run(
        read_member_options(FakeCaller(groups, entries), "/core/abilities", CONTEXT, {})
    ).value
    core = result["items"][0]
    assert core["ability_type"] == "kernel"
    assert [
        (row["key"], row["recorded_version"], row["is_latest"]) for row in core["versions"]
    ] == [
        ("0.4.0", "0.4.0", False),
        ("0.3.0", "0.3.0", False),
        ("0.2.0", "0.2.0", False),
        ("0.1.0", "0.1.0", False),
    ]
    assert [[item["key"] for item in row["operations"]] for row in core["versions"]] == [
        ["bind_member", "unbind_member"],
        ["run_script"],
        ["execute_tool"],
        ["end_task"],
    ]
    assert all(row["selectable"] for row in core["versions"])


def test_projects_member_identity_once_when_core_lists_duplicate_records():
    groups = [
        {
            "namespace": "ghrah",
            "name": "core",
            "full_name": "ghrah.core",
            "title": "核心",
            "ability_type": "kernel",
            "versions": [
                {"version": "0.1.0", "origin": "builtin", "problem": None, "is_latest": True},
            ],
        },
        {
            "namespace": "demo",
            "name": "report",
            "full_name": "demo.report",
            "title": "报告",
            "ability_type": "external",
            "versions": [
                {"version": "1.0.0", "origin": "external", "problem": None, "is_latest": True},
            ],
        },
    ]
    entries = [
        _entry("ghrah.core", "0.1.0", "end_task", "operation"),
        _entry("ghrah.core", "0.1.0", "describe_tool", "operation"),
        _entry("ghrah.core", "0.1.0", "describe_tool", "operation"),
        _entry("ghrah.core", "0.1.0", "load_skill", "operation"),
        _entry("ghrah.core", "0.1.0", "load_skill", "operation"),
        _entry("demo.report", "1.0.0", "fetch", "operation", "external"),
        _entry("demo.report", "1.0.0", "fetch", "operation", "external"),
    ]
    caller = FakeCaller(groups, entries)
    result = asyncio.run(read_member_options(caller, "/core/abilities", CONTEXT, {})).value
    kernel, report = result["items"]
    operations = kernel["versions"][0]["operations"]
    assert [row["key"] for row in operations] == ["describe_tool", "end_task", "load_skill"]
    assert [row["member"] for row in report["versions"][0]["operations"]] == ["demo.report.fetch"]


def test_member_options_paginate_by_package_and_resume_after_cursor():
    groups = [
        {
            "namespace": "demo",
            "name": f"pkg{index:02}",
            "full_name": f"demo.pkg{index:02}",
            "title": None,
            "ability_type": "external",
            "versions": [{"version": "1.0.0", "problem": "未安装", "is_latest": True}],
        }
        for index in range(23)
    ]
    caller = FakeCaller(groups, [])
    first = asyncio.run(read_member_options(caller, "/core/abilities", CONTEXT, {})).value
    assert len(first["items"]) == 20
    assert first["next_cursor"] == "demo.pkg19"
    second = asyncio.run(
        read_member_options(caller, "/core/abilities", CONTEXT, {"cursor": "demo.pkg19"})
    ).value
    assert [item["name"] for item in second["items"]] == ["pkg20", "pkg21", "pkg22"]
    assert second["next_cursor"] is None


@pytest.mark.parametrize(
    "arguments", [{"cursor": ""}, {"cursor": 1}, {"core_path": "/core/abilities"}, []]
)
def test_rejects_invalid_arguments_before_opening_core(arguments):
    caller = FakeCaller([], [])
    with pytest.raises(SubjectError, match="参数|游标") as error:
        asyncio.run(read_member_options(caller, "/core/abilities", CONTEXT, arguments))
    assert error.value.code == "INVALID_ARGUMENT"
    assert caller.opened == []


def test_core_read_failure_is_explicit_and_closes_handle():
    caller = FakeCaller([], [], failure="catalog_list")
    with pytest.raises(SubjectError, match="暂不可用") as error:
        asyncio.run(read_member_options(caller, "/core/abilities", CONTEXT, {}))
    assert error.value.code == "PROVIDER_UNAVAILABLE"
    assert caller.closed == ["catalog_groups:1", "catalog_list:2", "catalog-handle"]
