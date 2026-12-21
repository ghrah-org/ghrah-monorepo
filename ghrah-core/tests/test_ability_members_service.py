"""核验实例成员池服务的投影、整表校验与别名维护，以及适配器边界转换。"""

import re
from types import SimpleNamespace

import pytest
from ghrah.adapters.ability import AbilityMembersAdapter
from ghrah.entity import ActionOutcome
from ghrah.entity.ability import (
    local_member,
    qualified_member,
)
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.errors import CoreError
from ghrah.service.ability import InstanceMembersService


def _key(ref: dict[str, str]) -> tuple[str, str, str]:
    """把端口引用折叠为可比较的字典键。"""
    return (ref["package"], ref["version"], ref["member"])


class _Port:
    """以内存字典模拟成员池端口并记录调用。"""

    def __init__(self) -> None:
        """初始化固定快照、定义与候选状态。"""
        self.snapshot_rows: list[dict] = []
        self.states: dict[tuple[str, str, str], dict[str, bool]] = {}
        self.definitions: dict[tuple[str, str, str], dict] = {}
        self.problems: dict[tuple[str, str, str], str | None] = {}
        self.bindings_map: dict[tuple[str, str, str], list] = {}
        self.candidates: dict[tuple[str, str, str], dict | None] = {}
        self.calls: list[tuple] = []
        self.replaced: tuple | None = None
        self.replace_result = True

    def snapshot(self, agent_id: str) -> list[dict]:
        """记录快照读取。"""
        self.calls.append(("snapshot", agent_id))
        return [dict(row) for row in self.snapshot_rows]

    def state(self, ref: dict[str, str]) -> dict[str, bool] | None:
        """记录版本状态查询。"""
        self.calls.append(("state", _key(ref)))
        return self.states.get(_key(ref))

    def member(self, ref: dict[str, str]) -> dict:
        """返回定义或模拟目录缺失。"""
        self.calls.append(("member", _key(ref)))
        if _key(ref) not in self.definitions:
            raise CoreError("NOT_FOUND", "成员定义不存在")
        return self.definitions[_key(ref)]

    def problem(self, ref: dict[str, str]) -> str | None:
        """记录装配问题查询。"""
        self.calls.append(("problem", _key(ref)))
        return self.problems.get(_key(ref))

    def bindings(self, agent_id: str, ref: dict[str, str]) -> list:
        """返回固定工具绑定。"""
        self.calls.append(("bindings", agent_id, _key(ref)))
        return self.bindings_map.get(_key(ref), [])

    def template_candidate(self, ref: dict[str, str]) -> dict | None:
        """记录候选查询。"""
        self.calls.append(("candidate", _key(ref)))
        return self.candidates.get(_key(ref))

    def replace(self, agent_id: str, members: list[dict], bound: list[dict]) -> bool:
        """记录整表替换参数。"""
        self.replaced = (agent_id, members, bound)
        return self.replace_result


def _entry(
    namespace: str,
    name: str,
    member: str,
    version: str,
    *,
    kind: str = "operation",
    axes: dict | None = None,
    data: dict | None = None,
    versions: list[str] | None = None,
) -> dict:
    """构造归一化的实例成员快照项。"""
    ns, package = namespace.rsplit(".", 1)
    return {
        "namespace": ns,
        "name": package,
        "member": qualified_member(namespace, member),
        "type": kind,
        "version": version,
        "ability_type": kind,
        "data": data or {},
        "axes": axes or {},
        "versions": versions or [],
    }


def test_members_list_projects_versions_state_and_missing_version() -> None:
    """成员列表区分可用版本与缺失版本，并只在有版本时查询运行态。"""
    port = _Port()
    port.snapshot_rows = [
        _entry(
            "ghrah.fs",
            "read_file",
            "read_file",
            "0.2.0",
            axes={"visible": True, "bind": True},
            versions=["0.1.0", "0.2.0"],
        ),
        _entry(
            "ghrah.core",
            "describe_tool",
            "describe_tool",
            "",
            axes={"visible": False, "bind": False},
            data={"description": "目录回退说明"},
        ),
    ]
    valid = _key({"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"})
    port.states[valid] = {"bindable": True, "grantable": False}
    port.definitions[valid] = {"description": "读取文件"}
    port.problems[valid] = None
    port.bindings_map[valid] = [{"name": "read_file"}]
    port.candidates[valid] = {"bindable": True}
    missing = ("ghrah.core", "", "describe_tool")

    outcome = InstanceMembersService(port).list_members("a" * 32)

    assert outcome.effect == "NO_EFFECT"
    first, second = outcome.value["items"]
    assert first["ref"] == {
        "package": "ghrah.fs",
        "version": "0.2.0",
        "member": "ghrah.fs.read_file",
    }
    assert first["description"] == "读取文件"
    assert first["kind"] == "operation"
    assert first["visible"] is first["bind"] is first["allowed"] is True
    assert first["bindable"] is True and first["grantable"] is False
    assert first["available"] is True and first["problem"] is None
    assert first["bindings"] == [{"name": "read_file"}]
    assert first["versions"] == ["0.1.0", "0.2.0"]
    assert ("state", valid) in port.calls
    assert ("problem", valid) in port.calls and ("candidate", valid) in port.calls
    assert ("bindings", "a" * 32, valid) in port.calls

    assert second["ref"] == {
        "package": "ghrah.core",
        "version": "",
        "member": "ghrah.core.describe_tool",
    }
    assert second["description"] == "目录回退说明"
    assert second["visible"] is second["bind"] is second["bindable"] is False
    assert second["available"] is False
    assert second["problem"] == "缺少有效版本，无法解析绑定成员"
    assert second["bindings"] == []
    assert ("state", missing) not in port.calls
    assert ("problem", missing) not in port.calls
    assert ("candidate", missing) not in port.calls
    assert ("bindings", "a" * 32, missing) not in port.calls
    with pytest.raises(CoreError) as error:
        InstanceMembersService(port).list_members("bad id!")
    assert error.value.code == "INVALID_ARGUMENT"


def test_members_update_rejects_bad_shape_duplicates_and_missing_versions() -> None:
    """整表更新在服务入口拒绝坏项、重复成员和不可用版本。"""
    service = InstanceMembersService(_Port())
    good_ref = {"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"}
    with pytest.raises(CoreError) as agent:
        service.update_members("bad id!", [])
    assert agent.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as listing:
        service.update_members("a" * 32, "bad")
    assert listing.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as shape:
        service.update_members("a" * 32, [{"ref": good_ref, "visible": 1, "bind": True}])
    assert shape.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as hidden:
        service.update_members("a" * 32, [{"ref": good_ref, "visible": False, "bind": True}])
    assert hidden.value.code == "INVALID_ARGUMENT"

    port = _Port()
    port.candidates[_key(good_ref)] = None
    with pytest.raises(CoreError) as unavailable:
        InstanceMembersService(port).update_members(
            "a" * 32, [{"ref": good_ref, "visible": True, "bind": True}]
        )
    assert unavailable.value.code == "ABILITY_UNAVAILABLE"
    assert port.replaced is None

    port.candidates[_key(good_ref)] = {"bindable": True}
    port.definitions[_key(good_ref)] = {
        "namespace": "ghrah",
        "name": "fs",
        "member": "ghrah.fs.read_file",
        "type": "operation",
        "version": "0.2.0",
        "ability_type": "operation",
        "data": {"description": "读取文件"},
    }
    duplicate = [
        {"ref": good_ref, "visible": True, "bind": True},
        {
            "ref": {"package": "ghrah.fs", "version": "0.1.0", "member": "read_file"},
            "visible": True,
            "bind": True,
        },
    ]
    with pytest.raises(CoreError) as repeated:
        InstanceMembersService(port).update_members("a" * 32, duplicate)
    assert repeated.value.code == "INVALID_ARGUMENT"
    assert port.replaced is None


def test_members_update_builds_entries_preserves_alias_and_converts_mcp() -> None:
    """更新只为变化成员读取定义，保留旧别名，并为新工具生成别名与 MCP 数据。"""
    port = _Port()
    old_ref = {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"}
    old_key = ("ghrah.core", "0.1.0", "branch_info")
    port.snapshot_rows = [
        _entry(
            "ghrah.core",
            "branch_info",
            "branch_info",
            "0.1.0",
            axes={
                "visible": True,
                "bind": True,
                "tools": {"stable_alias": {"id": "kept", "default": True}},
            },
        )
    ]
    fs_ref = {"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"}
    mcp_ref = {"package": "ghrah.mcp", "version": "1.0.0", "member": "search"}
    unbound_ref = {"package": "ghrah.core", "version": "0.2.0", "member": "describe_tool"}
    port.candidates[_key(fs_ref)] = {"bindable": True}
    port.candidates[_key(mcp_ref)] = {"bindable": True}
    port.candidates[_key(unbound_ref)] = {"bindable": True}
    port.definitions[_key(fs_ref)] = {
        "namespace": "ghrah",
        "name": "fs",
        "member": "ghrah.fs.read_file",
        "type": "operation",
        "version": "0.2.0",
        "ability_type": "operation",
        "data": {"description": "读取文件"},
    }
    port.definitions[_key(mcp_ref)] = {
        "namespace": "ghrah",
        "name": "mcp",
        "member": "ghrah.mcp.search",
        "type": "tool",
        "version": "1.0.0",
        "ability_type": "operation",
        "data": {
            "description": "搜索",
            "mcp": {"server": "srv", "tool": "search", "read_only": True},
        },
    }
    port.definitions[_key(unbound_ref)] = {
        "namespace": "ghrah",
        "name": "core",
        "member": "ghrah.core.describe_tool",
        "type": "operation",
        "version": "0.2.0",
        "ability_type": "operation",
        "data": {"description": "说明"},
    }

    outcome = InstanceMembersService(port).update_members(
        "a" * 32,
        [
            {"ref": mcp_ref, "visible": True, "bind": True},
            {"ref": fs_ref, "visible": True, "bind": True},
            {"ref": old_ref, "visible": True, "bind": True},
            {"ref": unbound_ref, "visible": True, "bind": False},
        ],
    )

    assert outcome == ActionOutcome({"changed": True}, "EFFECT_OCCURRED")
    assert port.replaced is not None
    agent_id, desired, bound = port.replaced
    assert agent_id == "a" * 32
    assert [item["member"].rsplit(".", 1)[-1] for item in desired] == [
        "branch_info",
        "describe_tool",
        "read_file",
        "search",
    ]
    old, unbound, fs, mcp = desired
    assert old["axes"]["tools"] == {"stable_alias": {"id": "kept", "default": True}}
    assert unbound["axes"] == {"visible": True, "bind": False}
    assert fs["axes"]["visible"] is fs["axes"]["bind"] is True
    alias = fs["axes"]["tools"]["read_file"]
    assert alias["default"] is True and re.fullmatch(r"[0-9a-f]{32}", alias["id"])
    assert mcp["type"] == "mcp"
    assert mcp["data"] == {
        "description": "搜索",
        "server": "srv",
        "tool": "search",
        "read_only": True,
    }
    assert set(mcp["axes"]["tools"]) == {"search"}
    assert bound == [
        {"package": "ghrah.core", "version": "0.1.0", "member": "branch_info"},
        {"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"},
        {"package": "ghrah.mcp", "version": "1.0.0", "member": "search"},
    ]
    assert ("candidate", old_key) not in port.calls
    assert ("member", old_key) not in port.calls
    assert [call for call in port.calls if call[0] == "candidate"] == [
        ("candidate", _key(mcp_ref)),
        ("candidate", _key(fs_ref)),
        ("candidate", _key(unbound_ref)),
    ]


def test_members_adapter_translates_snapshot_and_toolrefs() -> None:
    """旧运行态适配器把存储记录归一化，并在端口边界转换 ToolRef。"""
    root = ToolRef("ghrah.fs", "0.2.0", "read_file")
    replacement = ToolRef("ghrah.fs", "0.2.0", "read_file")

    class Abilities:
        """校验 Core 侧收到的都是 ToolRef。"""

        def instance_member_snapshot(self, agent_id):
            """返回旧格式存储记录。"""
            assert agent_id == "a" * 32
            return [
                {
                    "namespace": "ghrah",
                    "name": "fs",
                    "member": "read_file",
                    "type": "operation",
                    "version": "0.2.0",
                    "ability_type": "operation",
                    "data": {"description": "说明"},
                    "axes": {"visible": True, "bind": True},
                }
            ]

        def member_problem(self, ref):
            """返回装配状态。"""
            assert ref == root
            return None

        def bindings(self, agent_id, ref):
            """返回工具别名绑定。"""
            assert ref == root
            return [{"name": "read_file"}]

        def replace_instance_members(self, agent_id, members, bound):
            """记录替换参数。"""
            assert bound == [replacement]
            return True

    class Library:
        """校验能力库侧收到的都是 ToolRef。"""

        def member_versions(self, package, local):
            """返回可切换版本。"""
            assert (package, local) == ("ghrah.fs", "read_file")
            return ["0.2.0"]

        def state(self, ref):
            """返回可绑定状态。"""
            assert ref == root
            return SimpleNamespace(bindable=True, grantable=True)

        def member(self, ref):
            """返回成员定义。"""
            assert ref == root
            return {"description": "读取文件"}

        def template_candidate(self, ref):
            """返回候选条件。"""
            assert ref == root
            return {"bindable": True}

    adapter = AbilityMembersAdapter(Abilities(), Library())
    rows = adapter.snapshot("a" * 32)
    assert rows[0]["member"] == "ghrah.fs.read_file"
    assert rows[0]["version"] == "0.2.0"
    assert rows[0]["versions"] == ["0.2.0"]
    assert rows[0]["data"] == {"description": "说明"}
    ref = {"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"}
    assert adapter.state(ref) == {"bindable": True, "grantable": True}
    assert adapter.member(ref) == {"description": "读取文件"}
    assert adapter.problem(ref) is None
    assert adapter.bindings("a" * 32, ref) == [{"name": "read_file"}]
    assert adapter.template_candidate(ref) == {"bindable": True}
    assert adapter.replace("a" * 32, [{"member": "read_file"}], [dict(ref)]) is True
    assert local_member("ghrah.fs", "ghrah.fs.read_file") == "read_file"
