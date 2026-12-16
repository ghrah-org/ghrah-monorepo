import pytest
from ghrah.agents.creation_policy import CreationPolicy
from ghrah.errors import CoreError


def test_creation_policy_only_normalizes_exact_grants():
    policy = CreationPolicy.parse(
        [
            {
                "package": "ghrah.core",
                "version": "0.2.0",
                "member": "search_tools",
                "kind": "operation",
            },
            {
                "package": "demo.files",
                "version": "1.2.0",
                "member": "read_file",
                "kind": "mcp",
            },
        ]
    )
    assert [(item.ref.member, item.kind) for item in policy.members] == [
        ("read_file", "operation"),
        ("search_tools", "operation"),
    ]
    assert not hasattr(policy, "bindings")


@pytest.mark.parametrize(
    "extra",
    [
        {"default_binding": "search_tools"},
        {"default_binding": None},
        {"default_binding": "discover"},
        {"alias": "search_tools"},
    ],
)
def test_creation_policy_rejects_creation_time_binding_fields(extra):
    with pytest.raises(CoreError, match="能力成员引用无效") as error:
        CreationPolicy.parse(
            [
                {
                    "package": "ghrah.core",
                    "version": "0.2.0",
                    "member": "search_tools",
                    "kind": "operation",
                    **extra,
                }
            ]
        )
    assert error.value.code == "INVALID_ARGUMENT"
