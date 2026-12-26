# SPDX-License-Identifier: Apache-2.0
"""从使用者的导入路径核验公开承诺和能力发布的装配边界。"""

import json
from dataclasses import asdict
from importlib import import_module
from importlib.resources import files
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ghrah.ability_management import publication
from ghrah.ability_management.service import AbilityManagement
from ghrah.executor_registry import tool_ref
from ghrah.legacy.ability.records import encode_tool_json
from ghrah.legacy.errors import CoreError
from ghrah.legacy.persistence.schema import SCHEMA_VERSION
from ghrah.legacy.validation import encoded_size, identifier
from ghrah_kernel.provider import ProviderFault, ProviderResult

ROOT = files("ghrah")
API = json.loads((ROOT / "contracts" / "python-api-v1.json").read_bytes())
CASES = json.loads((ROOT / "contracts" / "python-cases-v1.json").read_bytes())
CONFIG = {
    "observer_publication": {"path": "/observer", "descriptor": {"component": "core-abilities"}}
}


def test_consumer_symbols_and_storage():
    assert API["schema"] == CASES["schema"] == 1
    assert API["database_schema"] == SCHEMA_VERSION
    for module, names in API["modules"].items():
        namespace = import_module(module)
        for name in names:
            if not hasattr(namespace, name):
                import_module(f"{module}.{name}")
            assert hasattr(namespace, name), (module, name)


@pytest.mark.parametrize("case", CASES["cases"])
def test_calls(case):
    functions = {
        "tool_ref": lambda value: asdict(tool_ref(value)),
        "identifier": identifier,
        "encode_tool_json": encode_tool_json,
        "encoded_size": encoded_size,
    }
    function = functions[case["call"]]
    if "error" in case:
        with pytest.raises(CoreError) as exc:
            function(*case["args"])
        assert (exc.value.code, exc.value.effect_unknown) == (case["error"], False)
    else:
        assert function(*case["args"]) == case["result"]


async def test_headless_never_imports_observer(monkeypatch):
    monkeypatch.setattr(publication, "import_module", lambda _: pytest.fail("不应加载 Observer"))
    config = {"observer_publication": None}
    assert publication.resolve_publisher({}) is None
    stub = SimpleNamespace(_config=config, _publisher=publication.resolve_publisher(config))
    with pytest.raises(ProviderFault) as exc:
        await AbilityManagement.publish(stub, None, {})
    assert (exc.value.code, exc.value.effect) == ("ACCESS_DENIED", "NO_EFFECT")


def test_required_client_early_failure(tmp_path, monkeypatch):
    def missing(name):
        raise ModuleNotFoundError(name)

    monkeypatch.setattr(publication, "import_module", missing)
    with pytest.raises(ValueError, match="发布客户端"):
        AbilityManagement(None, {**CONFIG, "data_dir": str(tmp_path)})
    assert not list(tmp_path.iterdir())


async def test_publication_protocol(monkeypatch):
    async def old(caller):
        return None

    module = SimpleNamespace(publish_ui=old)
    monkeypatch.setattr(publication, "import_module", lambda _: module)
    with pytest.raises(ValueError, match="签名"):
        publication.resolve_publisher(CONFIG)
    module.publish_ui = AsyncMock(return_value=ProviderResult({"changed": True}, "EFFECT_OCCURRED"))
    stub = SimpleNamespace(_config=CONFIG, _publisher=publication.resolve_publisher(CONFIG))
    args = {"observer_domain": "domain:1", "generation": 5}
    caller = object()
    result = await AbilityManagement.publish(stub, caller, args)
    module.publish_ui.assert_awaited_once_with(caller, CONFIG, args)
    assert result.reported_effect == "EFFECT_OCCURRED"
