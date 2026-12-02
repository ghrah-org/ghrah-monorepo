# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""真实 Agent 循环通过 Linux Shell 交付只读项目中的获授产物。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from ghrah.ability.access import GrantPolicy
from ghrah.chat.content import TextBlock, ToolCallBlock, ToolResultBlock
from ghrah.chat.format import LLMResponse
from ghrah.chat.message import ChatMessage
from ghrah.protocol.ability_tree import GrantAbilityRequest
from ghrah.protocol.errors import ApiError
from ghrah.protocol.views.core import AgentAssemblySpec, AgentConfigPatch
from ouroboros import Context  # type: ignore[import-untyped]

from ghrah.subject.config import (
    AbilityConfig,
    ProjectConfig,
    SandboxUnitConfig,
    SubjectConfig,
    TaskStoreConfig,
)
from ghrah.subject.runtime.ouroboros_bridge import bridge_command
from ghrah.subject.sandbox.linux import execute_linux_shell
from ghrah.subject.units import mount_builtin_units
from ghrah.subject.units.core_cluster import CoreClusterRegistryUnit


class _DeliveryModel:
    """按顺序提交三次工具调用，记录 Agent 真正读到的工具回执。"""

    model = "local-delivery-test"

    def __init__(self) -> None:
        self.done = asyncio.Event()
        self.replies: dict[str, ToolResultBlock] = {}
        self.calls = iter(
            (
                ToolCallBlock(
                    id="edit",
                    name="write_file",
                    arguments={"file_path": "source.py", "content": "VALUE = 42\n"},
                ),
                ToolCallBlock(
                    id="test",
                    name="execute_command",
                    arguments={"command": "python3 -m unittest discover -s . -p test_source.py"},
                ),
                ToolCallBlock(
                    id="build",
                    name="execute_command",
                    arguments={"command": "python3 build.py"},
                ),
            )
        )

    def configure_tools(self, tools: Sequence[dict[str, Any]]) -> None:
        """模型只使用用例指定的三个调用。"""

    def apply_model_overrides(self, overrides: Any) -> None:
        """测试模型没有可覆盖的推理参数。"""

    async def generate(
        self, messages: list[ChatMessage], tools: list[dict[str, Any]] | None = None
    ) -> LLMResponse:
        """读取实际结果后交给 Agent 下一项工作。"""
        for message in messages:
            for block in message.content_blocks:
                if isinstance(block, ToolResultBlock):
                    self.replies[block.tool_call_id] = block
        if call := next(self.calls, None):
            return LLMResponse(content_blocks=[call])
        self.done.set()
        return LLMResponse(content_blocks=[TextBlock(text="Delivery complete")])


async def test_live_agent_edits_tests_and_builds_in_explicit_shell_write_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    dist = work / "dist"
    dist.mkdir()
    (work / "source.py").write_text("VALUE = 0\n")
    (work / "test_source.py").write_text(
        "import unittest\nfrom source import VALUE\n"
        "class SourceTest(unittest.TestCase):\n"
        "    def test_value(self):\n        self.assertEqual(VALUE, 42)\n"
    )
    (work / "build.py").write_text(
        "from pathlib import Path\nfrom source import VALUE\n"
        "try:\n    Path('forbidden.txt').write_text('denied')\n"
        "except OSError:\n    pass\n"
        "else:\n    raise RuntimeError('project root was writable')\n"
        "Path('dist/result.txt').write_text(f'result={VALUE}\\n')\n"
    )
    try:
        ready = await execute_linux_shell(
            "python3 --version", str(work), (str(work),), (), timeout=5, max_output_bytes=1024
        )
    except RuntimeError as exc:
        if any(
            reason in str(exc)
            for reason in (
                "requires Bubblewrap",
                "requires libseccomp",
                "loopback: Failed to create NETLINK_ROUTE socket",
                "No permissions to create a new namespace",
                "Creating new namespace failed: Operation not permitted",
            )
        ):
            pytest.skip(str(exc))
        raise
    if ready.exit_code == 127:
        pytest.skip("Linux 沙箱系统工具链需要 python3")
    assert ready.success, ready

    monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_INSTALL_ROOT", str(tmp_path / "abilities"))
    config = SubjectConfig(
        workspace_root=str(work),
        db_path=str(tmp_path / "subject.db"),
        manifest_root=str(tmp_path / "manifests"),
        sandbox_slice=SandboxUnitConfig(workspace_root=str(work), shell_backend="bubblewrap"),
        taskstore_slice=TaskStoreConfig(db_path=str(tmp_path / "taskstore.sqlite3")),
        project_slice=ProjectConfig(
            default_root_locator_template=str(tmp_path / "projects/{project_id}")
        ),
        ability=AbilityConfig(
            install_root=str(tmp_path / "abilities"),
            filesystem_roots=(str(work),),
            permission_authority="v2",
        ),
        ability_grant_policy=GrantPolicy(),
    )
    model = _DeliveryModel()
    async with Context() as ctx:
        await mount_builtin_units(
            ctx,
            config,
            profile="full",
            core_cluster_unit=CoreClusterRegistryUnit(config, llm_factory=lambda _: model),
        )
        created = await bridge_command(
            ctx,
            "project_create",
            {
                "name": "delivery",
                "writable_workspaces": [
                    {"locator": str(work)},
                ],
            },
        )
        assert created["success"], created
        project_id = created["data"]["project"]["project_id"]
        registry = ctx.get("core_cluster_registry")
        handle = registry.get_handle(project_id)
        started = await handle.create_assembly(
            AgentAssemblySpec.model_validate(
                {
                    "name": "delivery-agent",
                    "config": {
                        "model": {"endpoint_name": "local-delivery-test"},
                        "prompt": {"system_prompt": "Edit, test and produce the project artifact."},
                        "limits": {"max_iterations": 6, "communication_timeout": 15},
                    },
                    "members": [
                        {"member": "ghrah.fs.write_file"},
                        {"member": "ghrah.shell.execute_command"},
                    ],
                }
            )
        )
        agent = started.agent_id
        port = registry.port_for(project_id)
        before = await port.abilities.admin(agent_id=agent)
        shell = next(grant for grant in before.grants if "execute_command" in grant.members)
        assert shell.shell_write_roots == []
        written = GrantAbilityRequest(
            alias=shell.alias,
            instance_id=shell.instance_id,
            members=shell.members,
            allowed_roots=shell.roots,
            shell_write_roots=[str(dist)],
            expected_revision=before.revision,
        )
        with pytest.raises(ApiError):
            await port.abilities.grant(
                agent_id=agent,
                change=written.model_copy(update={"shell_write_roots": [str(tmp_path)]}),
            )
        result = await port.abilities.grant(agent_id=agent, change=written)
        assert result.revision > before.revision
        after = await port.abilities.admin(agent_id=agent)
        assert next(
            grant for grant in after.grants if grant.alias == shell.alias
        ).shell_write_roots == [str(dist)]
        assert any(tool.member == "execute_command" for tool in after.bound_tools)
        detail = await port.agents.config(agent_id=agent)
        assert any(grant.shell_write_roots == [str(dist)] for grant in detail.ability.grants)

        async def policy(mode: str, revision: int, *, allow_shell: bool = False) -> None:
            rules = [{"id": "shell", "match": {"member": "execute_command"}, "effect": "allow"}]
            await port.agents.update_config(
                agent_id=agent,
                change=AgentConfigPatch.model_validate(
                    {
                        "kind": "permission.replace",
                        "expected_revision": revision,
                        "policy": {"mode": mode, "rules": rules if allow_shell else []},
                    }
                ),
            )

        async def invoke(command: str, request_id: str) -> dict[str, Any]:
            reply = await port.dispatch_command(
                "execute_ability",
                {
                    "agent_name": "delivery-agent",
                    "ability_name": "execute_command",
                    "request_id": request_id,
                    "tool_args": {"command": command},
                },
            )
            assert reply is not None and reply["success"], reply
            return reply["data"]

        await policy("full_access", 0)
        stale = await invoke("pwd", "stale-grant")
        assert not stale["success"] and "Shell grant changed" in stale["result"]["error"], stale
        assert (await handle.stop_assembly(agent))["success"]
        resumed = await handle.start_assembly(agent)
        assert resumed.incarnation_id != started.incarnation_id

        await policy("read_only", 1, allow_shell=True)
        denied = await invoke("echo denied >dist/denied.txt", "read-only-mount")
        assert not denied["success"] and "Read-only file system" in denied["result"]["stderr"]
        assert not (dist / "denied.txt").exists()

        await policy("normal", 2, allow_shell=True)
        accepted = await port.mailbox.publish_external(
            sender="sandbox-test-operator",
            recipient_ids=[agent],
            content="Edit source.py, run the unit test, then generate dist/result.txt.",
            idempotency_key="linux-shell-delivery",
            await_reply=False,
        )
        async with asyncio.timeout(15):
            await model.done.wait()
            while True:
                delivery = await port.deliveries.get(
                    agent_id=agent, delivery_id=accepted.deliveries[0].delivery_id
                )
                assert delivery.state not in {"failed", "interrupted"}, delivery
                if delivery.state == "completed":
                    break
                await asyncio.sleep(0.01)
        assert set(model.replies) >= {"edit", "test", "build"}, model.replies
        assert all(model.replies[key].success for key in ("edit", "test", "build")), model.replies
        assert (work / "source.py").read_text() == "VALUE = 42\n"
        assert "Ran 1 test" in model.replies["test"].content
        assert (dist / "result.txt").read_text() == "result=42\n"
        assert not (work / "forbidden.txt").exists()

        await policy("normal", 3)
        async with asyncio.timeout(8), asyncio.TaskGroup() as tasks:
            pending_call = tasks.create_task(
                invoke("echo denied >dist/after-revoke.txt", "revoked-grant")
            )
            while not (pending := (await port.hitl.list_pending(agent_id=agent)).items):
                assert not pending_call.done(), (
                    pending_call.result() if pending_call.done() else None
                )
                await asyncio.sleep(0.01)
            current = await port.abilities.admin(agent_id=agent)
            cleared = written.model_copy(
                update={"shell_write_roots": [], "expected_revision": current.revision}
            )
            await port.abilities.grant(agent_id=agent, change=cleared)
            response = await bridge_command(
                ctx, "hitl_response", {"promise_id": pending[0].promise_id, "approved": True}
            )
            assert response["success"], response
        stale = pending_call.result()
        assert not stale["success"] and "Shell grant changed" in stale["result"]["error"], stale
        assert not (dist / "after-revoke.txt").exists()
