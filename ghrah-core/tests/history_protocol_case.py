"""为 Python 与 Node 提供同一套临时 Agent。标准输入输出只在本地测试中转发调用。"""

import asyncio
import json
import sys
from contextlib import asynccontextmanager, closing
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from ghrah.agent_management import HISTORY, AgentProvider
from ghrah.builtin_abilities import core_tools
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.service.management import AgentManagement
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core
from ghrah.legacy.errors import CoreError
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "protocol/core-abilities/agent"


@cache
def protocol(action: str) -> dict:
    """独立读取给定动作，无需加载其他契约。"""
    return yaml.safe_load((DOCS / f"{action}.yaml").read_text(encoding="utf-8"))


@cache
def validator(action: str, direction: str) -> Draft202012Validator:
    """以单份输入或输出 Schema 为本地引用根。"""
    return Draft202012Validator(protocol(action)[direction])


class _Model:
    supports_conversation = True

    async def step(self, inputs, tools):
        return "完成"


@asynccontextmanager
async def sample(path: Path):
    """通过真实命令准备短回包、多片状态、长迭代及超过一页的事件。"""
    with (
        open_core(path) as core,
        closing(AbilityLibrary(core, None, core_tools)) as library,
    ):
        management = AgentManagement(core, library)
        provider = AgentProvider(core, management, None, None)
        agents = []
        for name, prompt in (("short", "原提示"), ("long", "华" * 6200)):
            created, _ = management.create(
                "owner", request_id=name, name=name, model_endpoint="first", system_prompt=prompt
            )
            agent = created["agent_id"]
            core.abilities.grant(agent, ToolRef("ghrah.core", "0.1.0", "conversation"))
            target = core.messages.default_target(agent)
            run = core.agents.attach_run(agent, name)
            core.messages.accept_external("viewer", target, Submission(name, "开始"))
            result = await core.run_next(run, _Model())
            agents.append(
                {"agent_id": agent, "branch_id": target.branch_id, "turn_id": result.turn_id}
            )
        for index in range(50):
            core.contexts.create_branch(agent, f"旁支-{index}", f"side-{index}")
        yield core, provider, agents


async def _serve(path):
    async with sample(path) as (_, provider, agents):
        print(json.dumps(agents), flush=True)
        for line in sys.stdin:
            request = json.loads(line)
            action = request["action"]
            assert action in HISTORY
            try:
                result = await provider.invoke(
                    request.get("caller", "owner"), action, request["body"], permissions={action}
                )
                assert result.reported_effect == "NO_EFFECT"
                reply = {"value": result.value}
            except CoreError as exc:
                reply = {"error": exc.code}
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(_serve(Path(directory) / "history.db"))
