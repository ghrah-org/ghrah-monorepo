"""从组件和服务声明提取随 wheel 发布的 Subject 合同。"""

import argparse
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "ghrah-subject/src/ghrah_subject/bootstrap/subject_contract.json"


def contract(root: Path = ROOT) -> dict:
    """构建时核对两种发布模式，仅生命周期发布动作不同。"""
    with (root / "ghrah-subject/component.toml").open("rb") as file:
        provider = tomllib.load(file)["providers"]["subject"]
    with (root / "examples/subject-project-v2/services/subject.toml").open("rb") as file:
        service = tomllib.load(file)
    with (root / "examples/subject-project-v2/distribution.toml").open("rb") as file:
        bindings = tomllib.load(file)["services"]["subject"]["bindings"]
    for name in ("project", "agent-templates"):
        expected = provider["bindings"][name]
        if bindings[name] != {key: expected[key] for key in ("scheme", "path")}:
            raise ValueError(f"{name} 绑定不一致")
    schemes = provider["schemes"]
    other = service["schemes"]
    lifecycle = other["lifecycle"]["actions"]
    lifecycle[lifecycle.index("publish_ui")] = "publish"
    for name in schemes.keys() | other.keys():
        if schemes.get(name) != other.get(name):
            raise ValueError(f"Scheme 声明不一致 {name}: {schemes.get(name)} / {other.get(name)}")
    feature = service["observer"]["abilities"]
    return {
        "schemes": schemes,
        "bindings": {key: provider["bindings"][key] for key in ("project", "agent-templates")},
        "scheme": feature["scheme"],
        "resource": feature["resource"],
        "routes": {
            k: v
            for k, v in feature["routes"].items()
            if k.startswith("template-")
            or v["action"].startswith("template_")
            or k == "project-agent-create"
            or v["action"] == "project_agent_create"
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = json.dumps(contract(), ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if OUT.read_text(encoding="utf-8") != text:
            raise SystemExit("Subject 随包声明与组件或服务不一致")
    else:
        OUT.write_text(text, encoding="utf-8")
