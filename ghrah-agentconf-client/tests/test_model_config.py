import json
import sqlite3
from contextlib import closing

import pytest
from agentconf import AgentsConfig
from agentconf.storage.schema_v5 import Database as Schema5
from ghrah_agentconf_client.model_config import ModelConfig
from ghrah_kernel.provider import ProviderFault

CANARY = "test-private-value"


def invoke(config, action, /, **arguments):
    return config.invoke(action, arguments).value


def test_read_only_directory_leaves_new_database_uninitialized(tmp_path):
    path = tmp_path / "private" / "model.db"
    config = ModelConfig(path)
    directory = config.invoke("model_endpoint_names", {})
    assert directory.value == {"items": [], "next_cursor": None}
    assert directory.reported_effect == "NO_EFFECT"
    with pytest.raises(ProviderFault) as missing:
        config.invoke("status", {})
    assert missing.value.code == "STORAGE_UNAVAILABLE"
    assert not path.parent.exists()

    path.parent.mkdir()
    path.touch()
    assert config.invoke("model_endpoint_names", {}).value == directory.value
    assert path.stat().st_size == 0
    initialized = config.invoke("status", {}, initialize=True)
    assert initialized.reported_effect == "EFFECT_OCCURRED"
    assert initialized.value == {"schema_version": 6}
    assert config.invoke("status", {}, initialize=True).reported_effect == "NO_EFFECT"
    assert invoke(config, "capability_list")["items"]


@pytest.mark.parametrize("existing_empty_file", [False, True])
def test_rejected_writes_leave_uninitialized_database_untouched(tmp_path, existing_empty_file):
    path = tmp_path / "private" / "model.db"
    if existing_empty_file:
        path.parent.mkdir()
        path.touch()
    config = ModelConfig(path)
    for action, arguments in (
        ("provider_update", {"id": "missing", "expected_revision": 1, "config": {}}),
        ("endpoint_delete", {"id": "missing", "expected_revision": 1}),
        ("provider_create", {"config": {"name": "incomplete"}}),
    ):
        with pytest.raises(ProviderFault) as failure:
            config.invoke(action, arguments)
        assert failure.value.code == (
            "INVALID_ARGUMENT" if action == "provider_create" else "STORAGE_UNAVAILABLE"
        )
        assert failure.value.effect == "NO_EFFECT"
        assert path.parent.exists() == path.exists() == existing_empty_file
        if existing_empty_file:
            assert path.stat().st_size == 0
    assert config.invoke("status", {}, initialize=True).reported_effect == "EFFECT_OCCURRED"


def test_provider_uses_masked_views_and_conditional_updates(tmp_path):
    path = tmp_path / "model.db"
    config = ModelConfig(path)
    base_url = f"https://alice:{CANARY}@example.test:8642/{CANARY}?secret={CANARY}"
    options = {
        "default_headers": {"X-Token": CANARY},
        "nested": [CANARY, {"x": CANARY}],
        "timeout": 5,
    }
    row = invoke(
        config,
        "provider_create",
        config=dict(
            name="local",
            provider_type="custom",
            base_url=base_url,
            api_key=CANARY,
            connection_options=options,
        ),
    )
    assert config.invoke("status", {}).reported_effect == "NO_EFFECT"
    assert row["base_url"] == "https://example.test:8642"
    assert row["revision"] == 1
    assert row["api_key_configured"] is True
    assert CANARY not in json.dumps(row)
    assert "connection_options" not in invoke(config, "provider_list")["items"][0]
    assert invoke(config, "provider_get", id=row["id"]) == row
    unchanged = config.invoke(
        "provider_update",
        {
            "id": row["id"],
            "expected_revision": 1,
            "config": {},
        },
    )
    assert unchanged.value == row
    assert unchanged.reported_effect == "NO_EFFECT"
    view = row["connection_options"]
    view["timeout"] = 10
    update = config.invoke(
        "provider_update",
        {
            "id": row["id"],
            "expected_revision": 1,
            "config": {"connection_options": view, "name": "renamed"},
        },
    )
    assert update.reported_effect == "EFFECT_OCCURRED"
    assert update.value["revision"] == 2
    with AgentsConfig(path, read_only=True) as client:
        saved = client.get_provider("renamed")
        assert saved.base_url.get_secret_value() == base_url
        assert saved.api_key.get_secret_value() == CANARY
        assert saved.connection_options.get_secret_value() == {**options, "timeout": 10}
    with pytest.raises(ProviderFault) as conflict:
        invoke(
            config, "provider_update", id=row["id"], expected_revision=1, config={"api_key": None}
        )
    assert conflict.value.code == "REVISION_CONFLICT"
    assert conflict.value.effect == "NO_EFFECT"
    with pytest.raises(ProviderFault) as stale_mask:
        invoke(
            config,
            "provider_update",
            id=row["id"],
            expected_revision=1,
            config={"connection_options": {"missing": "**********"}},
        )
    assert stale_mask.value.code == "REVISION_CONFLICT"
    with pytest.raises(ProviderFault) as invalid:
        invoke(
            config,
            "provider_update",
            id=row["id"],
            expected_revision=2,
            config={"base_url": CANARY},
        )
    assert invalid.value.code == "INVALID_ARGUMENT"
    assert CANARY not in str(invalid.value)
    cleared = invoke(
        config, "provider_update", id=row["id"], expected_revision=2, config={"api_key": None}
    )
    assert cleared["api_key_configured"] is False
    invoke(config, "provider_delete", id=row["id"], expected_revision=3)
    replacement = invoke(
        config,
        "provider_create",
        config=dict(name="renamed", provider_type="custom", base_url="https://new.example.test"),
    )
    assert replacement["id"] != row["id"]
    with pytest.raises(ProviderFault) as missing:
        invoke(config, "provider_delete", id=row["id"], expected_revision=3)
    assert missing.value.code == "NOT_FOUND"
    assert invoke(config, "provider_list")["items"][0]["id"] == replacement["id"]


def test_endpoint_crud_directory_profile_and_resolved_preview(tmp_path):
    config = ModelConfig(tmp_path / "model.db")
    config.invoke("status", {}, initialize=True)
    profile = invoke(config, "capability_list", model_type="llm")["items"][0]
    by_name = invoke(config, "capability_list", query=profile["model_key"])
    assert profile in by_name["items"]
    detail = invoke(config, "capability_get", model_key=profile["model_key"])
    assert detail.keys() == {*profile, "capabilities"}

    provider = invoke(
        config,
        "provider_create",
        config=dict(
            name="shared",
            provider_type="openai",
            base_url=f"https://example.test/{CANARY}",
            api_key=CANARY,
        ),
    )
    fields = dict(
        provider_name="shared", model_name="test-model", api_format="openai.chat_completions"
    )
    row = invoke(
        config,
        "endpoint_create",
        config=dict(name="chat", capabilities_key=profile["model_key"], **fields),
    )
    invoke(
        config,
        "endpoint_create",
        config={
            **fields,
            "name": "embed",
            "model_type": "embedding",
            "api_format": "openai.embeddings",
        },
    )
    assert invoke(config, "endpoint_get", id=row["id"]) == row
    assert invoke(config, "endpoint_list", model_type="llm")["items"] == [row]
    assert invoke(config, "model_endpoint_names") == {
        "items": [{"id": row["id"], "name": "chat", "model_type": "llm"}],
        "next_cursor": None,
    }
    result = invoke(config, "endpoint_resolve", id=row["id"])
    assert result["endpoint_id"] == row["id"]
    assert result["metadata_model_key"] == profile["model_key"]
    assert result["provider_id"] == provider["id"]
    assert result["api_key_configured"] is True
    assert result["capability_sources"]
    assert CANARY not in json.dumps(result)
    assert sorted(invoke(config, "provider_references", id=provider["id"])["items"]) == [
        "chat",
        "embed",
    ]
    with pytest.raises(ProviderFault) as still_used:
        invoke(config, "provider_delete", id=provider["id"], expected_revision=provider["revision"])
    assert still_used.value.code == "RESOURCE_IN_USE"
    changed = invoke(
        config,
        "endpoint_update",
        id=row["id"],
        expected_revision=1,
        config={"name": "new-chat", "capabilities_key": None},
    )
    assert changed["revision"] == 2
    assert changed["capabilities_key"] is None
    assert invoke(config, "model_endpoint_names")["items"][0]["name"] == "new-chat"
    with pytest.raises(ProviderFault) as stale:
        invoke(config, "endpoint_delete", id=row["id"], expected_revision=1)
    assert stale.value.code == "REVISION_CONFLICT"
    invoke(config, "endpoint_delete", id=row["id"], expected_revision=changed["revision"])
    assert invoke(config, "model_endpoint_names")["items"] == []


def test_endpoint_directory_preserves_aliases_and_legacy_records_can_be_renamed(tmp_path):
    path = tmp_path / "model.db"
    fields = dict(
        provider_name="shared", model_name="fixture", api_format="openai.chat_completions"
    )
    with AgentsConfig(path) as client:
        client.create_provider("shared", "openai", "https://example.test")
        legacy = client.create_model_endpoint(name="x" * 257, **fields)
    config = ModelConfig(path)
    name = " " + "号" * 254 + " "
    row = invoke(config, "endpoint_create", config={**fields, "name": name})
    assert invoke(config, "model_endpoint_names")["items"] == [
        {"id": row["id"], "name": name, "model_type": "llm"}
    ]
    assert invoke(config, "endpoint_get", id=legacy.id)["name"] == legacy.name
    assert invoke(config, "endpoint_resolve", id=row["id"])["name"] == name
    for rejected in ("x" * 257, "two\nlines"):
        with pytest.raises(ProviderFault) as invalid:
            invoke(config, "endpoint_create", config={**fields, "name": rejected})
        assert invalid.value.code == "INVALID_ARGUMENT"
        with pytest.raises(ProviderFault) as invalid:
            invoke(
                config,
                "endpoint_update",
                id=row["id"],
                expected_revision=1,
                config={"name": rejected},
            )
        assert invalid.value.code == "INVALID_ARGUMENT"
    renamed = invoke(
        config, "endpoint_update", id=legacy.id, expected_revision=1, config={"name": "recovered"}
    )
    assert renamed["id"] == legacy.id
    assert [item["name"] for item in invoke(config, "model_endpoint_names")["items"]] == [
        name,
        "recovered",
    ]


def test_old_schema_returns_migration_required_without_modifying_rows(tmp_path):
    path = tmp_path / "before.db"
    previous = Schema5(path)
    previous.connect()
    previous.close()
    config = ModelConfig(path)
    with pytest.raises(ProviderFault) as migration:
        config.invoke("status", {})
    assert migration.value.code == "MIGRATION_REQUIRED"
    assert migration.value.effect == "NO_EFFECT"
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (5,)


def test_legacy_endpoint_name_does_not_enter_management_cursor(tmp_path):
    path = tmp_path / "model.db"
    legacy_name = "63" + "x" * 1023
    names = {f"{index:02}" for index in range(65)} - {"63"} | {legacy_name}
    with AgentsConfig(path) as client:
        provider = client.create_provider("fixture", "openai", "https://example.test")
        legacy = None
        for name in sorted(names):
            row = client.create_model_endpoint(
                provider.name, name, "fixture", "openai.chat_completions"
            )
            if name == legacy_name:
                legacy = row
    assert legacy is not None
    config = ModelConfig(path)
    for action, arguments in (("endpoint_list", {}), ("provider_references", {"id": provider.id})):
        first = invoke(config, action, **arguments)
        assert len(first["items"]) == 64
        assert len(first["next_cursor"]) < 128
        second = invoke(config, action, **arguments, cursor=first["next_cursor"])
        combined = first["items"] + second["items"]
        assert len(combined) == 65
        assert {row["name"] if isinstance(row, dict) else row for row in combined} == names
        assert second["next_cursor"] is None
    renamed = invoke(
        config, "endpoint_update", id=legacy.id, expected_revision=1, config={"name": "restored"}
    )
    assert renamed["id"] == legacy.id
    assert renamed["name"] == "restored"


@pytest.mark.parametrize("name_length", [13000, 24000])
def test_oversized_legacy_endpoint_has_repairable_management_view(tmp_path, name_length):
    path = tmp_path / "model.db"
    name = "旧" * name_length
    with AgentsConfig(path) as client:
        provider = client.create_provider("fixture", "openai", "https://example.test")
        client.create_model_endpoint(provider.name, "ordinary", "model", "openai.chat_completions")
        legacy = client.create_model_endpoint(
            provider.name, name, "model", "openai.chat_completions"
        )
    config = ModelConfig(path)
    listed = {row["id"]: row for row in invoke(config, "endpoint_list")["items"]}
    summary = listed[legacy.id]["name"]
    assert len(summary) < 150 and summary.startswith("旧") and legacy.id in summary
    assert {row["name"] for row in listed.values()} == {"ordinary", summary}
    assert set(invoke(config, "provider_references", id=provider.id)["items"]) == {
        "ordinary",
        summary,
    }
    assert invoke(config, "endpoint_get", id=legacy.id) == listed[legacy.id]
    assert listed[legacy.id]["name_truncated"] is True
    assert invoke(config, "endpoint_resolve", id=legacy.id)["name"] == summary
    assert invoke(config, "model_endpoint_names")["items"][0]["name"] == "ordinary"

    updated = invoke(
        config,
        "endpoint_update",
        id=legacy.id,
        expected_revision=1,
        config={"model_name": "updated"},
    )
    assert updated["name"] == summary
    with AgentsConfig(path, read_only=True) as client:
        assert client.get_model_endpoint_by_id(legacy.id).name == name
    renamed = invoke(
        config, "endpoint_update", id=legacy.id, expected_revision=2, config={"name": "restored"}
    )
    assert renamed["id"] == legacy.id
    assert renamed["name"] == "restored"
    assert "name_truncated" not in renamed
    assert set(invoke(config, "provider_references", id=provider.id)["items"]) == {
        "ordinary",
        "restored",
    }


def test_llm_directory_filters_format_without_hiding_management_records(tmp_path):
    path = tmp_path / "model.db"
    with AgentsConfig(path) as client:
        provider = client.create_provider("fixture", "openai", "https://example.test")
        client.create_model_endpoint(provider.name, "chat", "fixture", "openai.chat_completions")
        client.create_model_endpoint(provider.name, "ollama", "fixture", "ollama.chat")
    config = ModelConfig(path)
    formats = ["openai.chat_completions"]
    assert [
        row["name"] for row in invoke(config, "model_endpoint_names", api_formats=formats)["items"]
    ] == ["chat"]
    assert {row["name"] for row in invoke(config, "endpoint_list")["items"]} == {"chat", "ollama"}
