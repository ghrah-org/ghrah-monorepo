"""受信主体只读查询已提交身份，无配置泄漏或创建副作用。"""

from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.management import AgentManagement
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.agent_management import AgentProvider
from ghrah_kernel.provider import ProviderResult

LOOKUP = "agent_creation_get"


@pytest.fixture
def agents(tmp_path):
    with (
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as lib,
    ):
        management = AgentManagement(core, lib)
        yield core, management, AgentProvider(core, management, None, None)


async def test_committed_receipt_is_private_read_only_and_tracks_retirement(agents):
    core, commands, provider = agents
    key = {"request_id": "same"}
    db = core.agents._db

    async def query(owner, **fields):
        before = db.total_changes
        db.execute("PRAGMA query_only=ON")
        try:
            result = await provider.invoke(owner, LOOKUP, key, permissions={LOOKUP})
            assert result == ProviderResult({**key, **fields}, "NO_EFFECT")
            assert db.total_changes == before and not db.in_transaction
        finally:
            db.execute("PRAGMA query_only=OFF")

    await query("alice", state="absent")
    first, _ = commands.create("alice", name="private", system_prompt="private", **key)
    await query("bob", state="absent")
    other, _ = commands.create("bob", name="other", **key)
    assert first != other
    agent = first["agent_id"]
    for status in ["live", "retiring", "retired"]:
        if status != "live":
            core.agents.retire(agent, finish=status == "retired")
        await query("alice", state="committed", agent_id=agent, retirement_state=status)
        await query("bob", state="committed", agent_id=other["agent_id"], retirement_state="live")
    with pytest.raises(CoreError):
        await provider.invoke(
            "alice", "agent_get", {"agent_id": other["agent_id"]}, permissions={"agent_get"}
        )


@pytest.mark.parametrize(
    "args",
    [
        None,
        {},
        {"request_id": True},
        {"request_id": ""},
        {"request_id": "x" * 129},
        {"request_id": "req", "principal": "alice"},
        {"request_id": "req", "agent_id": "a" * 32},
        {"request_id": "req", "extra": False},
    ],
)
async def test_exact_request_and_explicit_permission(agents, args):
    core, _, provider = agents
    before = core.agents._db.total_changes
    with pytest.raises(CoreError) as invalid:
        await provider.invoke("alice", LOOKUP, args, permissions={LOOKUP})
    assert invalid.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as denied:
        await provider.invoke("alice", LOOKUP, {"request_id": "req"}, permissions={"agent_create"})
    assert denied.value.code == "ACCESS_DENIED"
    assert core.agents._db.total_changes == before
