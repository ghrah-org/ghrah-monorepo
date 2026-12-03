import json

import pytest
from agentconf import AgentsConfig
from ghrah_agentconf_client.model_config import ModelConfig
from ghrah_kernel.provider import ProviderFault

KEY = "fixture-secret-key"
URL = "https://test-user:fixture-password@example.test/mcp?token=fixture-query"
BINDING = {"target": "http_header", "name": "Authorization", "value_template": "Bearer {{auth}}"}


def invoke(config, action, /, **arguments):
    return config.invoke(action, arguments).value


def test_mcp_provider_lifecycle_and_resolved_http_binding(tmp_path):
    path = tmp_path / "connections.db"
    config = ModelConfig(path)
    provider = invoke(
        config,
        "mcp_provider_create",
        config={"name": "shared", "api_key": KEY, "default_binding": BINDING},
    )
    assert provider["api_key_configured"] and provider["default_binding"] == BINDING
    assert KEY not in json.dumps(provider)
    provider_id = provider["id"]
    server = invoke(
        config,
        "mcp_server_create",
        config={
            "name": "service",
            "transport": "streamable_http",
            "settings": {"url": URL, "headers": {"X-Fixture": KEY}},
            "auth": {"mode": "provider", "provider_id": provider_id, "binding_mode": "inherit"},
        },
    )
    server_id = server["id"]
    assert server["settings"] == {
        "url_origin": "https://example.test",
        "headers": {"X-Fixture": "**********"},
        "connect_timeout": None,
        "protocol_version_hint": None,
    }
    assert (
        "settings" not in invoke(config, "mcp_server_list", transport="streamable_http")["items"][0]
    )
    assert invoke(config, "mcp_server_list", transport="stdio")["items"] == []
    assert invoke(config, "mcp_provider_references", id=provider_id)["items"] == [
        {"id": server_id, "name": "service", "transport": "streamable_http"}
    ]
    with pytest.raises(ProviderFault) as in_use:
        invoke(config, "mcp_provider_delete", id=provider_id, expected_revision=1)
    assert in_use.value.code == "RESOURCE_IN_USE"
    assert in_use.value.effect == "NO_EFFECT"

    updated = invoke(
        config,
        "mcp_provider_update",
        id=provider_id,
        expected_revision=1,
        config={"name": "renamed"},
    )
    assert updated["revision"] == 2
    resolved = invoke(config, "mcp_server_resolve", id=server_id)
    assert resolved["auth"]["provider_id"] == provider_id
    assert resolved["auth"]["provider_name"] == "renamed"
    assert resolved["auth"]["provider_revision"] == 2
    assert resolved["auth"]["binding"] == BINDING
    for secret in (KEY, "fixture-password", "fixture-query"):
        assert secret not in json.dumps(resolved)

    with pytest.raises(ProviderFault) as stale:
        invoke(
            config,
            "mcp_provider_update",
            id=provider_id,
            expected_revision=1,
            config={"vendor": "stale"},
        )
    assert stale.value.code == "REVISION_CONFLICT"
    override = {**BINDING, "name": "X-Api-Key", "value_template": "{{auth}}"}
    changed = invoke(
        config,
        "mcp_server_update",
        id=server_id,
        expected_revision=1,
        config={
            "settings": {"headers": {"X-Fixture": "**********", "X-Second": KEY + "-second"}},
            "auth": {
                "mode": "provider",
                "provider_id": provider_id,
                "binding_mode": "override",
                "binding": override,
            },
        },
    )
    assert changed["revision"] == 2
    resolved = invoke(config, "mcp_server_resolve", id=server_id)
    assert resolved["auth"]["binding"] == override
    with AgentsConfig(path, read_only=True) as sdk:
        raw = sdk.get_mcp_server_by_id(server_id)
        assert raw.settings.url.get_secret_value() == URL
        assert raw.settings.headers.get_secret_value()["X-Fixture"] == KEY
        assert sdk.get_mcp_provider_by_id(provider_id).api_key.get_secret_value() == KEY

    cleared = invoke(
        config, "mcp_provider_update", id=provider_id, expected_revision=2, config={"api_key": None}
    )
    assert not cleared["api_key_configured"]
    assert not invoke(config, "mcp_server_resolve", id=server_id)["auth"]["key_configured"]
    invoke(config, "mcp_server_delete", id=server_id, expected_revision=2)
    invoke(config, "mcp_provider_delete", id=provider_id, expected_revision=3)
    assert invoke(config, "mcp_provider_list")["items"] == []


def test_mcp_stdio_and_external_reference_are_preserved_when_other_fields_change(tmp_path):
    path = tmp_path / "connections.db"
    config = ModelConfig(path)
    config.invoke("status", {}, initialize=True)
    binding = {"target": "stdio_env", "name": "CREDENTIAL", "value_template": "{{auth}}"}
    server = invoke(
        config,
        "mcp_server_create",
        config={
            "name": "local",
            "transport": "stdio",
            "settings": {
                "command": "/fixture/command",
                "args": [KEY, "a"],
                "env": {"TOKEN": KEY},
                "cwd": "/fixture/cwd",
            },
            "auth": {"mode": "external", "reference": KEY, "binding": binding},
        },
    )
    assert server["settings"]["command_configured"] and server["settings"]["cwd_configured"]
    assert server["auth"]["reference_configured"]
    summary = json.dumps(invoke(config, "mcp_server_resolve", id=server["id"]))
    assert all(value not in summary for value in (KEY, "/fixture/command", "/fixture/cwd"))

    updated = invoke(
        config,
        "mcp_server_update",
        id=server["id"],
        expected_revision=1,
        config={
            "settings": {"args": ["**********", "changed"], "cwd": None},
            "auth": {"mode": "external", "binding": {**binding, "name": "MCP_KEY"}},
        },
    )
    assert updated["auth"]["reference_configured"]
    assert not updated["settings"]["cwd_configured"]
    with AgentsConfig(path, read_only=True) as sdk:
        row = sdk.get_mcp_server_by_id(server["id"])
        assert row.auth.reference.get_secret_value() == KEY
        assert row.settings.command.get_secret_value() == "/fixture/command"
        assert row.settings.args.get_secret_value() == [KEY, "changed"]
        assert row.settings.env.get_secret_value() == {"TOKEN": KEY}


def test_mcp_transport_change_explicitly_replaces_settings_and_rejects_unknown_masks(tmp_path):
    path = tmp_path / "connections.db"
    config = ModelConfig(path)
    config.invoke("status", {}, initialize=True)
    row = invoke(
        config,
        "mcp_server_create",
        config={
            "name": "custom",
            "transport": "vendor-transport",
            "settings": {"nested": {"key": KEY}, "count": 1},
        },
    )
    updated = invoke(
        config,
        "mcp_server_update",
        id=row["id"],
        expected_revision=1,
        config={"settings": {"nested": {"key": "**********"}, "count": 2}},
    )
    assert updated["settings"] == {"options": {"nested": {"key": "**********"}, "count": 2}}
    with AgentsConfig(path, read_only=True) as sdk:
        saved = sdk.get_mcp_server_by_id(row["id"])
        assert saved.settings.options.get_secret_value()["nested"]["key"] == KEY
    with pytest.raises(ProviderFault) as invalid:
        invoke(
            config,
            "mcp_server_update",
            id=row["id"],
            expected_revision=2,
            config={"transport": "streamable_http", "settings": {"url": "**********"}},
        )
    assert invalid.value.code == "INVALID_ARGUMENT"
    switched = invoke(
        config,
        "mcp_server_update",
        id=row["id"],
        expected_revision=2,
        config={
            "transport": "streamable_http",
            "settings": {"url": URL},
            "auth": {"mode": "inline"},
        },
    )
    assert switched["transport"] == "streamable_http"
    assert switched["settings"]["url_origin"] == "https://example.test"
    assert switched["auth"]["mode"] == "inline"
