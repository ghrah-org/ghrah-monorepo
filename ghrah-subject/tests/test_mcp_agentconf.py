import pytest
from agentconf import AgentsConfig
from ghrah.errors import CoreError
from ghrah.mcp.runtime import Endpoint
from ghrah_subject.agent_runtime.ability_settings import ability_ports
from ghrah_subject.agent_runtime.mcp_agentconf import AgentconfMcpSource

URL = "https://example.test/mcp"
BINDING = {"target": "http_header", "name": "Authorization", "value_template": "Bearer {{auth}}"}


def test_agentconf_snapshot_reads_inline_headers_and_rejects_recreated_server(tmp_path):
    database = tmp_path / "config.db"
    source = AgentconfMcpSource(database)
    with pytest.raises(CoreError, match="无法读取 Agentconf"):
        source.resolve("inline")
    assert not database.exists()

    with AgentsConfig(database) as client:
        record = client.create_mcp_server(
            "inline",
            "streamable_http",
            {"url": URL, "headers": {"X-Token": "inline-fixture"}, "connect_timeout": 2.5},
            auth={"mode": "inline"},
        )
        snapshot = source.resolve("inline")
        connection = snapshot.connect()
        assert connection.url == URL
        assert connection.headers == {"X-Token": "inline-fixture"}
        assert connection.connect_timeout == 2.5
        client.delete_mcp_server(
            record.name, expected_revision=record.revision, expected_id=record.id
        )
        client.create_mcp_server("inline", "streamable_http", {"url": URL})
        with pytest.raises(CoreError) as conflict:
            snapshot.connect()
        assert conflict.value.code == "MCP_CONFIG_CHANGED"
    assert "inline-fixture" not in repr(connection)
    assert URL not in repr(connection)


@pytest.mark.parametrize(
    ("name", "transport", "settings", "auth", "code"),
    [
        ("stdio", "stdio", {"command": "fixture"}, None, "MCP_UNSUPPORTED_TRANSPORT"),
        ("custom", "sse", {"url": URL}, None, "MCP_UNSUPPORTED_TRANSPORT"),
        (
            "external",
            "streamable_http",
            {"url": URL},
            {"mode": "external", "reference": "fixture-ref", "binding": BINDING},
            "MCP_UNSUPPORTED_AUTH",
        ),
    ],
)
def test_unsupported_agentconf_connections_are_not_bound(
    tmp_path, name, transport, settings, auth, code
):
    database = tmp_path / "config.db"
    with AgentsConfig(database) as client:
        client.create_mcp_server(name, transport, settings, auth=auth)
    with pytest.raises(CoreError) as failure:
        AgentconfMcpSource(database).resolve(name)
    assert failure.value.code == code
    assert "fixture-ref" not in str(failure.value)


async def test_named_static_mcp_route_takes_priority(tmp_path, monkeypatch):
    database = tmp_path / "config.db"
    with AgentsConfig(database) as client:
        client.create_mcp_server("shared", "stdio", {"command": "fixture"})
    connections = []

    def connect(endpoint):
        connections.append(endpoint.url)
        raise CoreError("TOOL_UNAVAILABLE", "静态测试端点没有网络")

    monkeypatch.setattr(Endpoint, "connect", connect)
    _, tools = ability_ports(
        {"agentconf_db_path": str(database), "mcp_servers": {"shared": {"url": URL}}}, None
    )
    with pytest.raises(CoreError) as failure:
        await tools.discover("shared")
    assert failure.value.code == "MCP_UNAVAILABLE"
    assert connections == [URL]
