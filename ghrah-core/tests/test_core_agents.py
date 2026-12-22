import pytest
from ghrah.legacy.agents.entity.directory import (
    AgentRun,
    AgentTemplate,
)
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError


def test_agent_identity_config_branches_and_runtime_receipts(tmp_path):
    database = tmp_path / "core.sqlite3"
    template = AgentTemplate("worker", "chat-test", "简洁回答")
    with open_core(database, templates=(template,)) as core:
        a = core.agents.create("甲", template.template_id)
        b = core.agents.create("乙", template.template_id)
        assert {entry.agent_id for entry in core.agents.list()} == {a.agent_id, b.agent_id}
        assert a.model_endpoint == "chat-test" and a.config_revision == 0
        updated = core.agents.update_config(
            a.agent_id, expected_revision=0, model_endpoint="next", system_prompt="中文回答"
        )
        assert updated.config_revision == 1
        with pytest.raises(CoreError, match="修订已经变化") as conflict:
            core.agents.update_config(
                a.agent_id, expected_revision=0, model_endpoint="stale", system_prompt=""
            )
        assert conflict.value.code == "AGENT_CONFIG_CONFLICT"

        a_private, _ = core.contexts.create_branch(a.agent_id, "私有", "private")
        assert a_private["branch_id"] in {
            branch.branch_id for branch in core.action_chains.branches(a.agent_id)
        }
        assert core.action_chains.branches(b.agent_id) == (
            core.action_chains.default_branch(b.agent_id),
        )
        with pytest.raises(CoreError, match="模板不存在"):
            core.agents.create("未配置", "unknown")
        with pytest.raises(CoreError, match="名称已存在"):
            core.agents.create(a.name, template.template_id)

        first = core.agents.attach_run(a.agent_id, "run-a")
        assert core.agents.attach_run(a.agent_id, "run-a") == first
        with pytest.raises(CoreError, match="已有运行实例"):
            core.agents.attach_run(a.agent_id, "run-a-again")
        core.agents.detach_run(AgentRun(b.agent_id, first.instance_id))
        assert core.agents.get(a.agent_id).instance_id == first.instance_id
        core.agents.detach_run(first)
        again = core.agents.attach_run(a.agent_id, "run-a-again")
        core.agents.detach_run(first)
        assert core.agents.get(again.agent_id).instance_id == again.instance_id
        with pytest.raises(CoreError, match="标识已使用"):
            core.agents.attach_run(b.agent_id, "run-a")
    with open_core(database) as core:
        restored = core.agents.get(a.agent_id)
        assert restored.config_revision == 1 and restored.model_endpoint == "next"
        assert restored.instance_id is None
        assert a_private["branch_id"] in {
            branch.branch_id for branch in core.action_chains.branches(a.agent_id)
        }
