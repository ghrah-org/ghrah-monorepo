import pytest
from ghrah.legacy.agents.entity.creation_policy import CreationPolicy
from ghrah.legacy.errors import CoreError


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
    assert [(name, ref.package, ref.member) for name, ref in policy.bindings()] == [
        ("read_file", "demo.files", "read_file")
    ]


def test_creation_policy_derives_unique_default_bindings_for_duplicate_members():
    policy = CreationPolicy.parse(
        [
            {
                "package": "demo.files",
                "version": "1.0.0",
                "member": "read_file",
                "kind": "operation",
            },
            {
                "package": "demo.archive",
                "version": "2.0.0",
                "member": "read_file",
                "kind": "operation",
            },
        ]
    )
    assert [(name, ref.package) for name, ref in policy.bindings()] == [
        ("read_file", "demo.archive"),
        ("read_file_2", "demo.files"),
    ]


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
