"""为受管 Project Agent 集成测试生成独立发行版与模型目录。"""

import json
import re
from pathlib import Path

from agentconf import AgentsConfig

ROOT = Path(__file__).resolve().parents[2]


def model_edition(root: Path, port: int, *, slots: int = 1, mapping_grant: bool = True) -> Path:
    assets = root / "assets"
    assets.mkdir()
    for name in (
        "index.html",
        "app.js",
        "style.css",
        "theme.css",
        "vue.js",
        "project.js",
        "agent-manager.js",
        "navigation.js",
        "instance.js",
        "settings.js",
        "template-page.js",
        "ability.js",
        "connections.js",
    ):
        (assets / name).touch()
    config_path = root / "agentconf.db"
    with AgentsConfig(config_path) as config:
        config.create_provider("test-provider", "openai", f"http://127.0.0.1:{port}/v1")
        config.create_model_endpoint(
            "test-provider", "fixture-model", "test-model", "openai.chat_completions"
        )
        for endpoint in ("future", "future-branch-endpoint"):
            config.create_model_endpoint(
                "test-provider", endpoint, endpoint, "openai.chat_completions"
            )
        config.create_provider("other-provider", "openai", f"http://127.0.0.1:{port}/alternate/v1")
        config.create_model_endpoint(
            "other-provider", "alternate", "alternate-model", "openai.chat_completions"
        )
    sample = (ROOT / "examples/subject-abilities.toml").read_text()
    source = sample.replace("../ghrah-", f"{ROOT}/ghrah-")
    if not mapping_grant:
        source = source.replace(', "project_model_input"', "")
    source = re.sub(r'"ghrah-[^"]+/dist"', lambda _: json.dumps(str(assets)), source)
    for original, path in (
        (".ghrah-data/subject-project", root / "subject"),
        (".ghrah-data/core-management", root / "core"),
        (".ghrah-data/abilities", root / "abilities"),
    ):
        source = source.replace(json.dumps(original), json.dumps(str(path)))
    setting = f"agentconf_db_path = {json.dumps(str(config_path))}\n"
    for service in ("core-abilities", "agentconf-client"):
        source = source.replace(f"[settings.{service}]\n", f"[settings.{service}]\n" + setting)
    source += "\n[settings.project-agent-runtime]\n" + setting
    if slots != 1:
        source = source.replace(
            "[settings.core-abilities]\n", f"[settings.core-abilities]\nturn_slots = {slots}\n"
        )
    manifest = root / "edition.toml"
    manifest.write_text(source)
    return manifest
