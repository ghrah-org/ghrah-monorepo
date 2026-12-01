# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

import json
import sys
from pathlib import Path

import pytest
from ghrah_init.manifest import load_manifest
from ghrah_kernel.integration.assembly import host_configuration
from ghrah_kernel.integration.identity import StaticIdentityConfig

WORKSPACE = Path(__file__).resolve().parents[2]


@pytest.fixture
def manifests(tmp_path):
    source = (WORKSPACE / "examples/observer-counter.toml").read_text(encoding="utf-8")
    source = source.replace("../ghrah-", str(WORKSPACE / "ghrah-"))
    manifest = tmp_path / "distribution.toml"
    manifest.write_text(source, encoding="utf-8")
    return manifest


def test_component_catalog_is_separate_from_initial_services(manifests):
    distribution = load_manifest(manifests)
    assert distribution.initial == ("names", "observer")
    assert set(distribution.services) == {"names", "observer", "counter"}
    assert distribution.services["counter"].dependencies == ("names", "observer")


def test_manifest_rejects_missing_initial_dependency(manifests):
    data = manifests.read_text(encoding="utf-8").replace(
        'services = ["names", "observer"]', 'services = ["names", "counter"]'
    )
    manifests.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError, match="初始服务缺少就绪依赖"):
        load_manifest(manifests)


def test_manifest_rejects_dependency_cycle(manifests):
    observer = manifests.parent / "observer.toml"
    original = WORKSPACE / "ghrah-observer-backend/component.toml"
    observer.write_text(
        original.read_text(encoding="utf-8").replace(
            'requires_ready = ["names"]', 'requires_ready = ["names", "counter"]'
        ),
        encoding="utf-8",
    )
    manifests.write_text(
        manifests.read_text(encoding="utf-8").replace(str(original), str(observer)),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="服务依赖成环"):
        load_manifest(manifests)


def executable_component(manifests, entry):
    original = WORKSPACE / "ghrah-counter/component.toml"
    component = manifests.parent / "counter.toml"
    component.write_text(
        original.read_text(encoding="utf-8").replace('module = "ghrah_counter"', entry),
        encoding="utf-8",
    )
    manifests.write_text(
        manifests.read_text(encoding="utf-8").replace(str(original), str(component)),
        encoding="utf-8",
    )


def test_manifest_resolves_exec_and_uses_authoritative_grants(manifests):
    executable_component(
        manifests,
        f'exec = {{ program = "{sys.executable}", entry = "main.mjs", args = ["x", "x"] }}',
    )
    script = manifests.parent / "main.mjs"
    script.touch()
    distribution = load_manifest(manifests)
    catalog, _ = host_configuration(distribution.host)
    service = catalog.select("counter", "counter")
    assert service.command == (sys.executable, str(script), "x", "x")
    config = json.loads(service.configuration)
    observer = next(iter(config["entry_grants"]))
    identities = StaticIdentityConfig.from_dict(distribution.host["identities"])
    assert config["entry_grants"] == {
        observer: {**identities.grant(observer, "system", "counter"), "expiry": None}
    }


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ('module = "ghrah_counter"\nexec = { program = "node" }', "只能选择一种"),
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
