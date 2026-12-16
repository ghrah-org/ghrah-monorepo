import pytest
from ghrah.agents.creation_policy import CreationPolicy
from ghrah.errors import CoreError


def test_creation_policy_normalizes_automatic_system_entry_binding():
    policy = CreationPolicy.parse(
        [
            {
                "package": "ghrah.core",
                "version": "0.2.0",
                "member": "search_tools",
                "kind": "operation",
                "default_binding": "search_tools",
            },
            {
                "package": "demo.files",
                "version": "1.2.0",
                "member": "read_file",
                "kind": "operation",
                "default_binding": "read",
            },
        ]
    )
    assert [(item.ref.member, item.default_binding) for item in policy.members] == [
        ("read_file", "read"),
        ("search_tools", None),
    ]
    assert [(name, ref.member) for name, ref in policy.bindings()] == [("read", "read_file")]


def test_creation_policy_rejects_custom_alias_for_system_entry():
    with pytest.raises(CoreError, match="系统入口按有效授权自动声明") as error:
        CreationPolicy.parse(
            [
                {
                    "package": "ghrah.core",
                    "version": "0.2.0",
                    "member": "search_tools",
                    "kind": "operation",
                    "default_binding": "discover",
                }
            ]
        )
    assert error.value.code == "TOOL_UNAVAILABLE"
