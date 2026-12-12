"""验证 Project Scheme 通过实际 Core 权威受理和回读 Agent 分支投递。"""

from contextlib import closing

import pytest
from ghrah.ability.builtin.core_tools import core_tools
from ghrah.ability.package.library import AbilityLibrary
from ghrah.agents.directory import AgentTemplate
from ghrah.communication.submission import Submission
from ghrah.core import open_core
from ghrah.errors import CoreError
from ghrah_core.project_runtime.project_agents import ProjectAgents
from ghrah_core.project_runtime.project_sources import ProjectAgentSource, ProjectSources
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.kernel_client import CallResult
from ghrah_kernel.protocol import ErrorRecord
from ghrah_kernel.provider import ProviderFault
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.projects import Projects
from ghrah_subject.protocol import ProjectProtocol
from ghrah_subject.storage import SubjectError, open_database
from ghrah_subject.template_store import Templates


class LocalCoreCaller:
    """测试使用同一个 Core Provider 的业务分发，并模拟传输回执。"""

    def __init__(self, agents):
        self._agents = agents

    async def open(self, path, *, actions):
        assert path == "/scheme/agent/default"
        return actions[0]

    async def invoke(self, handle, action, arguments, *, deadline):
        assert handle == action
        try:
            result = self._agents.invoke(action, arguments)
        except CoreError as exc:
            return CallResult(
                "call",
                "SETTLED",
                "DISPATCHED",
                "PROVIDER_REPORTED_NO_EFFECT",
                None,
                ErrorRecord(exc.code, str(exc)),
            )
        return CallResult(
            "call",
            "SETTLED",
            "DISPATCHED",
            f"PROVIDER_REPORTED_{result.reported_effect}",
            result.value,
            None,
        )

    async def wait(self, invocation):
        return invocation

    async def close(self, _handle):
        pass


async def test_project_agent_message_uses_live_source_and_exact_recipient_branch(tmp_path):
    with (
        open_database(tmp_path / "project.db") as db,
        open_core(tmp_path / "core.db") as core,
        closing(AbilityLibrary(core, None, core_tools)) as abilities,
    ):
        caller = LocalCoreCaller(ProjectAgents(core, abilities))
        protocol = ProjectProtocol(
            db,
            data_dir=tmp_path,
            agent_management=(
                caller,
                "/scheme/agent/default",
                {"path": "unused", "token": "unused"},
            ),
        )
        store = AgentStore(db)
        project = (
            Projects(db).create("admin", request_id="project", name="项目").value["project_id"]
        )
        template = (
            Templates(db)
            .create(
                "admin",
                request_id="template",
                config={"namespace": "test", "name": "sample", "system_prompt": ""},
            )
            .value["template_id"]
        )

        def create_agent(name):
            pending, _ = store.prepare("admin", name, project, template, 1, name, "", [])
            source = ProjectAgentSource(project, pending["request_id"], name, 1, 3, 10.0)
            agent, _ = ProjectSources(core.agents).create(source, AgentTemplate("sample"), tuple)
            store.finish(pending["request_id"], agent)
            return agent

        def activate(agent, instance_id, domain):
            run = core.agents.attach_run(agent, instance_id)
            protocol.agent_access.admit(
                {
                    "service": f"project-agent:{agent}",
                    "agent_id": agent,
                    "project_id": project,
                    "instance_id": instance_id,
                    "domain_id": domain,
                }
            )
            return run

        sender, receiver = create_agent("sender"), create_agent("receiver")
        run = activate(sender, "1" * 32, "domain:sender")
        path = f"/projects/{project}"
        context = ProviderContext("worker", "session", "domain:sender", None, "project", path)
        assert protocol.open(path, ["message_send", "message_get"]) == [
            "message_send",
            "message_get",
        ]
        with pytest.raises(SubjectError, match="没有此资源的动作许可"):
            protocol.open(path, [])
        target_session, _ = core.contexts.create_branch(receiver, "收信任务", "new-context")
        main = next(
            branch
            for branch in core.action_chains.branches(receiver)
            if branch.branch_id == target_session["branch_id"]
        )
        branch, _ = core.contexts.fork(receiver, main.branch_id, main.head_node_id, "委派", "fork")
        payload = {
            "target_agent_id": receiver,
            "branch_id": branch["branch_id"],
            "request_id": "message",
            "text": "检查任务",
        }
        with pytest.raises(ProviderFault) as idle:
            await protocol.invoke(path, context, "message_send", payload)
        assert idle.value.code == "STALE_DELIVERY"

        core.messages.accept_external(
            "viewer",
            core.messages.default_target(sender),
            Submission("work", "开始"),
        )
        source_claim = core.messages.claim(run)
        result = (await protocol.invoke(path, context, "message_send", payload)).value
        replay = (await protocol.invoke(path, context, "message_send", payload)).value
        assert replay == {**result, "created": False}
        with pytest.raises(ProviderFault) as changed:
            await protocol.invoke(
                path, context, "message_send", {**payload, "branch_id": main.branch_id}
            )
        assert changed.value.code == "IDEMPOTENCY_CONFLICT"

        receiver_run = activate(receiver, "2" * 32, "domain:receiver")
        claim = core.messages.claim(receiver_run)
        assert claim.turn.delivery.branch_id == branch["branch_id"]
        assert claim.turn.message.sender_branch_id == source_claim.turn.delivery.branch_id
        assert claim.turn.message.sender_turn_id == source_claim.turn.turn_id
        completed = core.messages.complete(claim, "任务回复")
        core.agents.detach_run(receiver_run)
        core.messages.complete(source_claim, "派发成功")
        read = {"message_id": result["message_id"]}
        data = (await protocol.invoke(path, context, "message_get", read)).value
        assert data["turns"][0]["reply"]["message_id"] == completed.reply.message_id
        assert data["turns"][0]["branch_id"] == branch["branch_id"]
        other = ProviderContext("worker", "session", "unknown-domain", None, "project", path)
        with pytest.raises(SubjectError) as denied:
            await protocol.invoke(path, other, "message_get", read)
        assert denied.value.code == "ACCESS_DENIED"
        protocol.attachments.close()
