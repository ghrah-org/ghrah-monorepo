# SPDX-License-Identifier: Apache-2.0
"""只依赖内核公开契约与服务的公开启动输入，不加载业务组件。"""

import json
import sys
import tomllib
from pathlib import Path

import pytest
from fixture_manifest import SOURCE_KERNEL
from ghrah_kernel.integration.contracts import NAMESPACE_SCHEMES
from ghrah_service_manager import subject_environment as inputs
from ghrah_service_manager.agent_intents import FILE
from ghrah_service_manager.manifest import _assemble_manifest
from ghrah_service_manager.release_files import ReleaseFiles
from ghrah_service_manager.runtime_plan import _settings

FIXTURES = Path(__file__).parent / "fixtures"
DEFAULTS = FIXTURES / "launch-defaults-v1.toml"
CASES = json.loads((FIXTURES / "launch-cases-v1.json").read_bytes())["cases"]
DB = "GHRAH_SUBJECT_DB_PATH"


def _owner():
    return {
        "provider": "project",
        "kind": "project",
        "definition": ("ghrah-subject", "subject"),
        "launch": {"module": "example.receiver"},
        "schemes": {"probe": {"contract": "example/v1", "actions": ["read"]}},
    }


def _settings_for(owner, settings, projections=None):
    files = ReleaseFiles(FIXTURES, {})
    files.artifacts[DEFAULTS] = {"kind": "assets", "format": "toml-defaults"}
    service = {
        "configuration": {"defaults_artifact": DEFAULTS.name},
        "settings": settings,
        "projections": projections or [],
    }
    return _settings("receiver", service, owner, files, {})


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_application_owns_interpretation(case, tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    for name in ("ghrah_subject", "agentconf", "ghrah_service_manager_legacy"):
        monkeypatch.setitem(sys.modules, name, None)
    owner = _owner()
    settings = _settings_for(owner, case["settings"])
    spec = NAMESPACE_SCHEMES[0]
    providers = {
        "names": {
            "provider": "namespace",
            "kind": "namespace",
            "launch": {"module": "ghrah_kernel.integration.entry"},
            "schemes": {spec["name"]: {"contract": spec["contract"], "actions": spec["actions"]}},
        },
        "receiver": owner,
        "worker": {
            **_owner(),
            "definition": ("ghrah-subject", "worker"),
            "launch": {"module": "ghrah_subject.agent_runtime.project_worker"},
        },
    }
    raw = {
        "version": "test",
        "services": list(providers),
        "settings": {"receiver": settings},
    }
    path = tmp_path / "plan.json"
    environment = {**case["environment"], "GHRAH_SUBJECT_TOKEN": "private-value", "PATH": "unused"}
    result = _assemble_manifest(path, raw, providers, {}, environment, kernel=SOURCE_KERNEL)
    receiver = result.services["receiver"].launch
    assert dict(receiver.environment) == case["environment"]
    config = json.loads(receiver.configuration)
    assert config["launch_inputs"] == {
        "schema": 1,
        "manifest": str(path),
        "base_dir": str(tmp_path),
        "environment": list(case["environment"]),
        "init_protected": [],
    }
    assert all(config[k] == v for k, v in case["settings"].items())
    for key in ("worker", "names"):
        launch = result.services[key].launch
        assert not launch.environment
        assert not {"launch_inputs", "agentconf_db_path", "ability_install_root"} & set(
            json.loads(launch.configuration)
        )
    assert "private-value" not in caplog.text + str(result.host)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": True},
        {"schema": 2},
        {"extra": True},
        {"environment": "PATH"},
        {"environment": ["GHRAH_SUBJECT_TOKEN"]},
        {"environment": ["PATH"]},
        {"environment": [DB, DB]},
        {"environment": [None]},
    ],
)
def test_bad_declarations(bad):
    with pytest.raises(ValueError, match="launch_inputs"):
        inputs.declaration(_owner(), {"schema": 1, "environment": []} | bad)


def test_untrusted_request():
    declaration = tomllib.loads(DEFAULTS.read_text())["launch_inputs"]
    with pytest.raises(ValueError, match="服务定义"):
        _settings_for({**_owner(), "definition": ("other", "subject")}, {})
    with pytest.raises(ValueError, match="保留"):
        _settings_for(_owner(), {"launch_inputs": declaration})
    with pytest.raises(ValueError, match="保留"):
        _settings_for(
            _owner(),
            {},
            [{"kind": "literal", "source": "test", "value": declaration, "to": "/launch_inputs"}],
        )


def test_scope_and_intent_migration(tmp_path):
    owner = _owner()
    owner["launch_keys"] = inputs.declaration(owner, {"schema": 1, "environment": [DB]})
    policy = {"subject": "app", "template": "worker", "data_dir": str(tmp_path / "init")}
    kwargs = dict(manifest=tmp_path / "plan", initial=("app",), policy=policy, policy_dir=None)
    settings = {"app": {"data_dir": str(tmp_path)}}
    with pytest.raises(ValueError, match="唯一"):
        inputs.configure({"app": owner, "other": owner}, settings, {}, **kwargs)
    with pytest.raises(ValueError, match="管理策略"):
        inputs.configure({"app": owner}, settings, {}, **(kwargs | {"initial": ()}))
    with pytest.raises(ValueError, match="环境字符串"):
        inputs.configure({"app": owner}, settings, {DB: "bad\0path"}, **kwargs)
    env, intent = inputs.configure(
        {"app": owner}, settings, {DB: "a", "GHRAH_SUBJECT_LOG_LEVEL": "INFO"}, **kwargs
    )
    assert env == {"app": ((DB, "a"),)}
    assert str(intent) == owner["launch_inputs"]["intent_dir"] == policy["data_dir"]
    assert owner["launch_inputs"]["init_protected"] == [str(intent)]
    (tmp_path / FILE).touch()
    with pytest.raises(ValueError, match="须显式迁移"):
        inputs.configure({"app": owner}, settings, {}, **kwargs)


def test_no_legacy_fallback(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "ghrah_service_manager_legacy", None)
    with pytest.raises(ValueError, match="配套的旧管理器"):
        inputs.configure(
            {"old": {**_owner(), "launch": {"module": "ghrah_subject"}}},
            {},
            {},
            manifest=tmp_path / "plan",
            initial=("old",),
            policy=None,
            policy_dir=None,
        )
