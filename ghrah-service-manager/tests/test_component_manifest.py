# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import json
import platform
import sys
import tomllib
from pathlib import Path

import pytest
from fixture_manifest import load_manifest
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.worker import CALLER_IPC_ENV

WORKSPACE = Path(__file__).resolve().parents[2]


OBSERVER = WORKSPACE / "ghrah-observer-backend/component.toml"
PROBE = WORKSPACE / "ghrah-observer-web/e2e/fixtures/probe/component.toml"
NODE_ENTRY = 'exec = { program = "node", entry = "main.mjs" }'
PYTHON_ENTRY = 'module = "fixture_probe"'
HOST_CALLER_MODE = (
    "nonblocking" if sys.platform == "linux" and platform.machine() == "x86_64" else "threaded"
)


@pytest.fixture
def manifests(tmp_path):
    probe = tmp_path / "probe.toml"
    probe.write_text(PROBE.read_text(encoding="utf-8").replace(NODE_ENTRY, PYTHON_ENTRY))
    components = [str(WORKSPACE / "ghrah-kernel/component.toml"), str(OBSERVER), str(probe)]
    manifest = tmp_path / "distribution.toml"
    manifest.write_text(
        f"""
schema = 1
version = "test-distribution"
services = ["names", "observer"]
components = {json.dumps(components, ensure_ascii=False)}

[[access]]
subject = "observer"
resource = "probe"
actions = ["read"]
""",
        encoding="utf-8",
    )
    return manifest


def test_component_catalog_is_separate_from_initial_services(manifests):
    distribution = load_manifest(manifests)
    assert distribution.initial == ("names", "observer")
    assert set(distribution.services) == {"names", "observer", "probe"}
    assert distribution.services["probe"].dependencies == ("names", "observer")


def test_manifest_without_subject_ignores_legacy_subject_environment(manifests):
    env = {"GHRAH_SUBJECT_DB_PATH": ""}
    distribution = load_manifest(manifests, environment=env)
    for record in distribution.host["launches"]:
        assert dict(record["environment"]) == {CALLER_IPC_ENV: HOST_CALLER_MODE}


@pytest.mark.parametrize(
    ("system", "machine", "mode"),
    [
        ("linux", "x86_64", "nonblocking"),
        ("linux", "aarch64", "threaded"),
        ("darwin", "x86_64", "threaded"),
    ],
)
def test_manifest_selects_platform_default(manifests, monkeypatch, system, machine, mode):
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    distribution = load_manifest(manifests, environment={})
    for service in distribution.services.values():
        assert dict(service.launch.environment)[CALLER_IPC_ENV] == mode


def test_manifest_can_pin_distribution_caller_to_threaded(manifests, monkeypatch):
    data = manifests.read_text(encoding="utf-8")
    manifests.write_text('python_caller_ipc_default = "threaded"\n' + data, encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    distribution = load_manifest(manifests, environment={})
    for service in distribution.services.values():
        assert dict(service.launch.environment)[CALLER_IPC_ENV] == "threaded"


@pytest.mark.skipif(sys.platform != "linux", reason="验证 Linux 非阻塞 Caller 配置")
def test_manifest_selects_python_caller_default_and_service_override(manifests):
    data = manifests.read_text(encoding="utf-8")
    manifests.write_text(
        'python_caller_ipc_default = "nonblocking"\n'
        + data
        + '\n[python_caller_ipc]\nobserver = "threaded"\n',
        encoding="utf-8",
    )
    distribution = load_manifest(manifests)
    catalog, _ = host_configuration(distribution.host)
    for key, service in distribution.services.items():
        launch = catalog.select(key, service.launch.kind)
        assert dict(launch.environment)[CALLER_IPC_ENV] == (
            "threaded" if key == "observer" else "nonblocking"
        )


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ('python_caller_ipc_default = "auto"\n', "python_caller_ipc_default"),
        ("python_caller_ipc = {observer = 1}\n", r"python_caller_ipc\.observer"),
        ('python_caller_ipc = {missing = "threaded"}\n', "已声明 Python module"),
    ],
)
def test_manifest_rejects_invalid_caller_ipc(manifests, config, error):
    data = manifests.read_text(encoding="utf-8")
    manifests.write_text(config + data, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        load_manifest(manifests)


def test_manifest_rejects_nonblocking_caller_on_unsupported_platform(manifests, monkeypatch):
    data = manifests.read_text(encoding="utf-8")
    manifests.write_text('python_caller_ipc_default = "nonblocking"\n' + data, encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(ValueError, match="仅支持 Linux"):
        load_manifest(manifests)


def test_subject_config_rejects_conflicts_and_redacts_unused_values(tmp_path, caplog):
    manifest = WORKSPACE / "examples/subject-project.toml"
    retired = {"GHRAH_SUBJECT_OBSERVER_HTTP_API_TOKEN": "unused-fixture-token"}
    distribution = load_manifest(manifest, environment=retired)
    assert dict(distribution.services["subject"].launch.environment) == {
        CALLER_IPC_ENV: HOST_CALLER_MODE
    }
    assert "GHRAH_SUBJECT_OBSERVER_HTTP_API_TOKEN" in caplog.text
    assert retired["GHRAH_SUBJECT_OBSERVER_HTTP_API_TOKEN"] not in caplog.text

    path = tmp_path / "subject.sqlite3"
    with pytest.raises(ValueError, match="data_dir 与 GHRAH_SUBJECT_DB_PATH 冲突"):
        load_manifest(manifest, environment={"GHRAH_SUBJECT_DB_PATH": str(path)})
    assert not path.exists()


def test_manifest_rejects_missing_initial_dependency(manifests):
    data = manifests.read_text(encoding="utf-8").replace(
        'services = ["names", "observer"]', 'services = ["names", "probe"]'
    )
    manifests.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError, match="开机缺少硬依赖：observer"):
        load_manifest(manifests)


def test_manifest_rejects_dependency_cycle(manifests):
    observer = manifests.parent / "observer.toml"
    observer.write_text(
        OBSERVER.read_text(encoding="utf-8").replace(
            'requires_ready = ["names"]', 'requires_ready = ["names", "probe"]'
        ),
        encoding="utf-8",
    )
    manifests.write_text(
        manifests.read_text(encoding="utf-8").replace(str(OBSERVER), str(observer)),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="服务依赖成环"):
        load_manifest(manifests)


def executable_component(manifests, entry):
    component = manifests.parent / "probe.toml"
    component.write_text(component.read_text(encoding="utf-8").replace(PYTHON_ENTRY, entry))


def test_manifest_resolves_exec_and_uses_authoritative_grants(manifests):
    executable_component(
        manifests,
        f'exec = {{ program = "{sys.executable}", entry = "main.mjs", args = ["x", "x"] }}',
    )
    script = manifests.parent / "main.mjs"
    script.touch()
    distribution = load_manifest(manifests)
    catalog, _ = host_configuration(distribution.host)
    service = catalog.select("probe", "probe")
    assert service.command == (sys.executable, str(script), "x", "x")
    assert CALLER_IPC_ENV not in dict(service.environment)
    config = json.loads(service.configuration)
    observer = next(iter(config["entry_grants"]))
    identities = StaticIdentityConfig.from_dict(distribution.host["identities"])
    assert config["entry_grants"] == {
        observer: {**identities.grant(observer, "system", "probe"), "expiry": None}
    }


def test_manifest_rejects_python_caller_override_for_executable(manifests):
    executable_component(manifests, f'exec = {{ program = "{sys.executable}" }}')
    data = manifests.read_text(encoding="utf-8")
    manifests.write_text('python_caller_ipc = {probe = "threaded"}\n' + data, encoding="utf-8")
    with pytest.raises(ValueError, match="已声明 Python module"):
        load_manifest(manifests)


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ('module = "fixture_probe"\nexec = { program = "node" }', "只能选择一种"),
        ("", "只能选择一种"),
        ('exec = { program = "/missing-program", entry = "main.mjs" }', "找不到可执行程序"),
        (f'exec = {{ program = "{sys.executable}", entry = "../main.mjs" }}', "目录内的文件"),
        (f'exec = {{ program = "{sys.executable}", args = ["--caller-fd=3"] }}', "不能覆盖"),
    ],
)
def test_manifest_rejects_invalid_exec(manifests, entry, error):
    executable_component(manifests, entry)
    with pytest.raises(ValueError, match=error):
        load_manifest(manifests)


def test_ghrah_release_does_not_register_independent_quality_service():
    release = tomllib.loads(
        (WORKSPACE / "examples/ghrah/distribution.toml").read_text(encoding="utf-8")
    )
    assert {"ghrah-quality", "quality-web"}.isdisjoint(release["components"])
    assert "quality" not in release["services"]
    assert "quality" not in release["settings"]
    assert "quality" not in release["boot"]["enabled"]
    assert "quality" not in release["projections"]
    assert "quality" not in release["integrations"]["observer"]
    assert all(
        rule.get("subject") != "quality" and rule.get("resource") != "quality"
        for rule in release["access"]
    )


def test_ghrah_release_does_not_register_evolution_provider():
    release = tomllib.loads(
        (WORKSPACE / "examples/ghrah/distribution.toml").read_text(encoding="utf-8")
    )
    assert {"ghrah-evolution", "evolution-web"}.isdisjoint(release["components"])
    assert "evolution" not in release["services"]
    assert "evolution" not in release["settings"]
    assert "evolution" not in release["boot"]["enabled"]
    assert "evolution" not in release["projections"]
    assert "evolution" not in release["integrations"]["observer"]
    assert all(
        rule.get("subject") != "evolution" and rule.get("resource") != "evolution"
        for rule in release["access"]
    )
    assert release["settings"]["model-gateway"]["allowed_purposes"] == []


@pytest.mark.parametrize(
    ("key", "component", "definition", "distributions"),
    [
        (
            "core-runtime",
            "component.toml",
            "examples/core-minimal/services/core-runtime.toml",
            ("core-minimal",),
        ),
        (
            "core-abilities",
            "core-management.toml",
            "ghrah-core/core-abilities.toml",
            ("ghrah", "subject-abilities-v2"),
        ),
    ],
)
def test_core_release_matches_registered_schemes_and_bindings(
    key, component, definition, distributions
):
    def load(path):
        return tomllib.loads((WORKSPACE / path).read_text(encoding="utf-8"))

    provider = load(f"ghrah-core/{component}")["providers"][key]
    schemes = provider["schemes"]
    if key == "core-runtime":
        assert set(schemes) == {"agent", "ability", "message"}
    else:
        actions = schemes["lifecycle"]["actions"]
        actions[actions.index("publish")] = "publish_ui"
    assert schemes == load(definition)["schemes"]
    for action in ("register_executor", "admit_executor", "withdraw_executor"):
        assert [name for name, spec in schemes.items() if action in spec["actions"]] == ["ability"]
    for distribution in distributions:
        release = load(f"examples/{distribution}/distribution.toml")
        assert release["services"][key]["bindings"] == {
            name: {"path": binding["path"], "scheme": binding["scheme"]}
            for name, binding in provider["bindings"].items()
        }
