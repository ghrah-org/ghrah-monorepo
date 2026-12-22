"""生成符合旧安装目录和 lock 的测试能力包。"""

import sys
from pathlib import Path

import yaml
from ghrah.legacy.ability.package.digest import DIGEST_ALGORITHM, collect_files, tree_digest
from ghrah.legacy.ability.package.lock import (
    InstallLock,
    InstallSource,
    McpLock,
    lock_filename,
    write_lock,
)
from ghrah.legacy.ability.package.schema_fields import DEFAULT_EXECUTION

SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}
PYTHON = """from pydantic import BaseModel
from ghrah.legacy.types.results import ActionOutcome, ActionResult
from ._helper import PREFIX

class Input(BaseModel, extra="forbid"):
    text: str

class Output(BaseModel, extra="forbid"):
    text: str

async def execute(call, services):
    if call.arguments["text"] == "runtime":
        import os, sys
        return ActionResult(ActionOutcome.SUCCESS, {"text": f"{os.getpid()}:{id(sys)}"})
    if call.arguments["text"] == "call-id":
        return ActionResult(ActionOutcome.SUCCESS, {"text": call.tool_call_id})
    return ActionResult(ActionOutcome.SUCCESS, {"text": PREFIX + call.arguments["text"]})
"""


def install_fixture(
    root: Path, version: str, *, with_scripts: bool = False, python_source: str = PYTHON
) -> Path:
    """创建一个 Operation 和两个 Skill 的旧版安装。"""
    package = "example/report"
    target = root / package / version
    operations = target / "operations"
    operations.mkdir(parents=True)
    (operations / "render.py").write_text(python_source, encoding="utf-8", newline="\n")
    (operations / "_helper.py").write_text(
        f"PREFIX = {version!r}\n", encoding="utf-8", newline="\n"
    )
    identity = {"namespace": "example", "name": "report"}
    members = [
        {
            **identity,
            "member": "example.report.render",
            "type": "operation",
            "version": version,
            "ability_type": "external",
            "axes": {"visible": True, "bind": True},
            "data": {
                "title": "Render",
                "description": "渲染测试报告",
                "input_schema": SCHEMA,
                "output_schema": SCHEMA,
                "execution": DEFAULT_EXECUTION,
                "path": f"{package}/{version}/operations/render.py",
            },
        },
    ]
    for key in ["report-guide", "review-guide"]:
        path = f"skills/{key}/SKILL.md"
        file = target / path
        file.parent.mkdir(parents=True)
        file.write_text(
            f"---\nname: {key}\ndescription: 测试技能\n---\n\n包内技能正文。\n",
            encoding="utf-8",
            newline="\n",
        )
        resources = {}
        for role, directory in (("assets", "assets"), ("references", "references")):
            relative = f"skills/{key}/{directory}/example.md"
            attachment = target / relative
            attachment.parent.mkdir()
            attachment.write_text(role, encoding="utf-8", newline="\n")
            resources[role] = {"example": {"path": relative, "media_type": "text/markdown"}}
        if with_scripts and key == "report-guide":
            scripts = target / f"skills/{key}/scripts"
            scripts.mkdir()
            examples = {
                "render": (
                    "import json, os, sys\n"
                    "request = json.load(sys.stdin)\n"
                    "assert request['protocol'] == 'ghrah.skill-script.request.v1'\n"
                    "assert request['tool_call_id'] == 'script'\n"
                    "data = request['arguments']\n"
                    "secret = bool(os.getenv('GHRAH_TEST_SECRET'))\n"
                    "print(json.dumps({'result': data['value'], 'secret': secret}))\n"
                ),
                "slow": "import time\ntime.sleep(30)\n",
                "large": "print('x' * 100000)\n",
                "other": "print('{}')\n",
            }
            for name, body in examples.items():
                (scripts / f"{name}.py").write_text(body, encoding="utf-8", newline="\n")
            resources["scripts"] = {
                name: {"path": f"skills/{key}/scripts/{name}.py", "media_type": "text/x-python"}
                for name in examples
            }
        members.append(
            {
                **identity,
                "member": f"example.report.{key}",
                "type": "skill",
                "version": version,
                "ability_type": "external",
                "axes": {"visible": True, "bind": True},
                "data": {
                    "title": key,
                    "description": "测试技能",
                    "path": f"{package}/{version}/{path}",
                    "media_type": "text/markdown",
                    **resources,
                },
            }
        )
    document = {
        "format": "ghrah.ability-definition",
        "schema_version": "2",
        "identity": {**identity, "version": version},
        "title": "示例报告",
        "description": "正常安装的 Ability 包",
        "members": members,
    }
    (target / "ability.yaml").write_text(
        yaml.safe_dump(document, allow_unicode=True), encoding="utf-8", newline="\n"
    )
    files = collect_files(target)
    write_lock(
        target.parent / lock_filename(version),
        InstallLock(
            package_digest=tree_digest(files),
            digest_algorithm=DIGEST_ALGORITHM,
            installed_at="2026-12-02T00:00:00Z",
            source=InstallSource(kind="directory", ref="test"),
            files=files,
        ),
    )
    return target


def install_mcp_fixture(root: Path, *, timeout_ms: int = 500) -> None:
    """安装一个引用已配置 MCP 端点的快照。"""
    path = root / "mcp" / "demo" / "1.0.0"
    path.mkdir(parents=True)
    definition = {
        "format": "ghrah.ability-definition",
        "schema_version": "1",
        "origin": "mcp",
        "identity": {"namespace": "mcp", "name": "demo", "version": "1.0.0"},
        "title": "MCP Test",
        "description": "测试 MCP 快照",
        "mcp": {"server": "demo"},
        "members": {
            "operations": {
                "render": {
                    "title": "Render",
                    "description": "格式化文本",
                    "input_schema": SCHEMA,
                    "output_schema": {
                        "type": "object",
                        "properties": {"content": {"type": "string"}},
                        "required": ["content"],
                    },
                    "execution": {**DEFAULT_EXECUTION, "timeout_ms": timeout_ms},
                    "mcp": {"server": "demo", "tool": "render_document", "read_only": True},
                }
            }
        },
    }
    (path / "ability.yaml").write_text(yaml.safe_dump(definition), encoding="utf-8", newline="\n")
    files = collect_files(path)
    date = "2026-12-02T00:00:00Z"
    write_lock(
        path.parent / lock_filename("1.0.0"),
        InstallLock(
            package_digest=tree_digest(files),
            digest_algorithm=DIGEST_ALGORITHM,
            installed_at=date,
            source=InstallSource("mcp"),
            files=files,
            mcp=McpLock(fetched_at=date, stale=False),
        ),
    )


if __name__ == "__main__":
    install_fixture(Path(sys.argv[1]), sys.argv[2])
