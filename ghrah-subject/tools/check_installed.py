# SPDX-License-Identifier: Apache-2.0
"""从隔离解释器读取已安装的 Subject，核对消费契约和可选登记接口。"""

import ast
import asyncio
import importlib
import json
import logging
import sys
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import AsyncMock

import ghrah_subject
from ghrah_subject import __main__, navigation_nodes
from ghrah_subject.agent_runtime import project_worker
from ghrah_subject.bootstrap.observer import publish_ui
from ghrah_subject.config import resolve_launch


def _imports(root: Path, contract: Path) -> dict:
    known = json.loads(contract.read_bytes())["modules"]
    used = {}
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.ImportFrom) and not node.level and node.module:
                names = [(node.module, item.name) for item in node.names]
            elif isinstance(node, ast.Import):
                names = [item.name.rsplit(".", 1) for item in node.names if "." in item.name]
            else:
                continue
            for module, name in names:
                if module == "ghrah" or module.startswith("ghrah."):
                    assert name in known.get(module, []), (module, name)
                    assert hasattr(importlib.import_module(module), name), name
                    used.setdefault(module, set()).add(name)
    assert used
    return {k: sorted(v) for k, v in sorted(used.items())}


def _configuration(cases: Path) -> None:
    base = Path.cwd() / "inputs"
    base.mkdir()
    for case in json.loads(cases.read_bytes())["cases"]:
        launch = {
            "schema": 1,
            "environment": list(case["environment"]),
            "manifest": str(base / "runtime-plan.json"),
            "base_dir": str(base),
            "init_protected": [],
        }
        try:
            config, _, _ = resolve_launch(
                {**case["settings"], "launch_inputs": launch}, case["environment"]
            )
        except ValueError as error:
            assert case["error"] in str(error)
        else:
            for key, value in case["expected"].items():
                if key == "log_level":
                    assert logging.getLevelName(config.log_level) == value
                else:
                    assert getattr(config, key) == base / value
    assert not list(base.iterdir())


async def _client() -> None:
    import ghrah_observer_client

    assert find_spec("ghrah_observer_backend.server") is None
    assert ghrah_observer_client.REGISTRY_CONTRACT == "ghrah.observer.registry/v1"
    caller = AsyncMock()
    caller.open_receipt.return_value = {"handle_id": "h", "domain_id": "web"}
    config = {"observer_publication": {"path": "/observer", "descriptor": {"component": "subject"}}}
    for changed in (True, False):
        caller.call.return_value = {"registered": True, "changed": changed}
        result = await publish_ui(caller, config, {"generation": 1, "observer_domain": "web"})
        assert result.reported_effect == ("EFFECT_OCCURRED" if changed else "NO_EFFECT")
    assert caller.close.await_count == 2


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("验收需要启用断言")
    if len(sys.argv) == 1:
        asyncio.run(_client())
    else:
        root = Path(ghrah_subject.__file__).parent
        assert root.is_relative_to(sys.prefix)
        assert __main__.run and navigation_nodes.run and project_worker.__file__
        for key in ("ghrah_service_manager", "ghrah_observer_backend", "ghrah_observer_client"):
            assert find_spec(key) is None
        _configuration(Path(sys.argv[2]))
        used = _imports(root, Path(sys.argv[1]))
        Path(sys.argv[3]).write_text(json.dumps(used, indent=2) + "\n")
