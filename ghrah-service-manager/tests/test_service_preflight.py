# SPDX-License-Identifier: Apache-2.0
"""从实际交付记录装入普通服务和模板，验证定义与派生计划的一致性。"""

import copy
import hashlib
import json
import stat
import subprocess
import sys

import pytest
from ghrah_service_manager.release_files import ReleaseFiles
from ghrah_service_manager.service_contract import (
    ServiceError,
    load_service,
    parse_service,
    resolve_entry,
)
from ghrah_service_manager.service_preflight import check_services

CATALOG = """kind = "service"
schema = 1
id = "catalog"
provider = "directory"
service_kind = "worker"
entry = {type = "executable", artifact = "bin", args = ["--serve"]}
schemes.directory = {contract = "catalog/v1", actions = ["read", "write"]}
exports.models = {scheme = "directory", actions = ["read"], resource = "/models"}
config.file_artifact = "config"
lifecycle.start_timeout_ms = 50
restart.policy = "never"
"""


def test_service_bytes_use_only_the_given_content(tmp_path):
    path = tmp_path / "catalog.toml"
    path.write_bytes(CATALOG.encode())
    expected = load_service(path)
    path.write_bytes(b"invalid")
    assert parse_service(CATALOG.encode(), path) == expected
    with pytest.raises(ServiceError, match="文件名"):
        parse_service(CATALOG.encode(), tmp_path / "wrong.toml")
    with pytest.raises(ServiceError, match="1048576"):
        parse_service(b" " * (1024 * 1024 + 1), path)
    with pytest.raises(ServiceError, match="catalog.toml"):
        parse_service(b"\xff", path)


CLIENT = """kind = "service"
schema = 1
id = "client"
provider = "reader"
service_kind = "worker"
entry = {type = "python-module", artifact = "lib", module = "client"}
schemes.tools = {contract = "tools/v1", actions = ["run"]}
dependencies.store = {component = "catalogue", definition = "catalog"}
imports.models = {contract = "catalog/v1", actions = ["read"], mount_setting = "/models"}
"""


def _component(root, name, data):
    folder = root / "components" / name
    folder.mkdir(parents=True)
    artifacts = {}
    for key, (path, kind, fmt, content) in data.items():
        file = folder / path
        file.write_text(content, encoding="utf-8")
        info = {
            "path": path,
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "mode": stat.S_IMODE(file.stat().st_mode),
        }
        artifacts[key] = {"kind": kind, "format": fmt, "path": path, "files": [info]}
    record = {
        "kind": "component",
        "schema": 1,
        "component_schema": 3,
        "id": name,
        "artifacts": artifacts,
    }
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps(record), encoding="utf-8")
    return {
        "manifest": manifest.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
    }


@pytest.fixture
def delivery(tmp_path):
    catalog = _component(
        tmp_path,
        "catalogue",
        {
            "spec": ("catalog.toml", "assets", "ghrah-service", CATALOG),
            "bin": ("run", "executable", None, "..."),
            "config": ("default.cfg", "assets", "config-file", "..."),
            "other": ("other.cfg", "assets", "config-file", "..."),
        },
    )
    reader = _component(
        tmp_path,
        "reader",
        {
            "lib": ("entry.whl", "package", "wheel", "..."),
            "role": ("client.toml", "assets", "ghrah-service", CLIENT),
            "binary": ("run", "executable", None, "..."),
            "fake": ("other.toml", "assets", "config-file", CLIENT),
        },
    )
    files = ReleaseFiles(tmp_path, {"catalogue": catalog, "reader": reader})
    store = {
        "definition": {
            "component": "catalogue",
            "path": "components/catalogue/catalog.toml",
            "id": "catalog",
        },
        "provider": "directory",
        "kind": "worker",
        "entry": {"type": "executable", "path": "components/catalogue/run", "args": ["--serve"]},
        "configuration": {"file_artifact": "components/catalogue/default.cfg"},
        "schemes": {"directory": {"contract": "catalog/v1", "actions": ["read", "write"]}},
        "lifecycle": {"start_timeout_ms": 50},
        "restart": {"policy": "never"},
        "bindings": {
            "public": {
                "scheme": "directory",
                "path": "/store",
                "scope": "system",
                "namespace": "system",
            }
        },
        "imports": {},
        "dependencies": {},
        "projections": [],
    }
    client = {
        "definition": {
            "component": "reader",
            "path": "components/reader/client.toml",
            "id": "client",
        },
        "provider": "reader",
        "kind": "worker",
        "entry": {
            "type": "python-module",
            "path": "components/reader/entry.whl",
            "module": "client",
        },
        "configuration": {},
        "bindings": {},
        "schemes": {"tools": {"contract": "tools/v1", "actions": ["run"]}},
        "imports": {"models": {"service": "data", "binding": "public", "export": "models"}},
        "dependencies": {"store": "data"},
        "projections": [
            {
                "source": "imports.viewer.models",
                "to": "/models",
                "kind": "literal",
                "value": "/store/models",
            }
        ],
    }
    plan = {
        "services": {"data": store},
        "templates": {"viewer": client},
        "access": [
            {
                "subject": "viewer",
                "resource": "data",
                "actions": ["read"],
                "sources": {"read": ["access.0", "imports.viewer.models"]},
            }
        ],
    }
    check_services(plan, files)
    return plan, files


@pytest.mark.parametrize(
    ("path", "value", "failure"),
    [
        ("services.data.provider", "other", "provider"),
        ("services.data.kind", "other", "kind"),
        ("services.data.definition.id", "other", "definition.id"),
        ("services.data.definition.component", "reader", "definition.path"),
        ("services.data.entry.args", ["--different"], "entry.args"),
        ("services.data.entry.path", "components/reader/run", "entry.path"),
        ("services.data.schemes.directory.actions", ["write", "read"], "actions"),
        ("services.data.schemes.directory.contract", "different/v1", "contract"),
        ("services.data.lifecycle.start_timeout_ms", 50.0, "lifecycle"),
        ("services.data.restart.policy", "on-failure", "restart.policy"),
        (
            "services.data.configuration.file_artifact",
            "components/catalogue/other.cfg",
            "configuration",
        ),
        ("templates.viewer.definition.path", "components/reader/other.toml", "ghrah-service"),
        ("templates.viewer.entry.module", "alternate", "templates.viewer.entry.module"),
        ("templates.viewer.provider", "alternate", "templates.viewer.provider"),
        ("templates.viewer.dependencies", {}, "dependencies"),
        ("templates.viewer.dependencies.store", "viewer", "普通服务"),
        ("templates.viewer.imports", {}, "导入槽位"),
        ("templates.viewer.imports.models.export", "unknown", "导出"),
        ("templates.viewer.projections", [], "缺少导入投影"),
        ("services.data.bindings.public.path", "/new", "imports.viewer.models.value"),
        ("services.data.bindings.public.scheme", "missing", "bindings.public"),
        ("access", [], "缺少派生授权"),
    ],
)
def test_preflight_rejects_drift(delivery, path, value, failure):
    plan, files = delivery
    *parents, key = path.split(".")
    item = plan
    for part in parents:
        item = item[part]
    item[key] = value
    with pytest.raises(ValueError, match=failure):
        check_services(plan, files)


def test_reused_definition_and_distinct_instances(delivery):
    plan, files = delivery
    second = copy.deepcopy(plan["services"]["data"])
    second["bindings"]["public"]["path"] = "/second"
    plan["services"]["second"] = second
    check_services(plan, files)
    for name in ("bad--name", "bad-"):
        plan["services"][name] = plan["services"].pop("second")
        with pytest.raises(ValueError, match="无效标识"):
            check_services(plan, files)
        plan["services"]["second"] = plan["services"].pop(name)


def test_automatic_grant_cannot_be_omitted_or_invented(delivery):
    plan, files = delivery
    for sources in ([], ["access.0"], ["imports.viewer.models", "imports.viewer.other"]):
        plan["access"][0]["sources"]["read"] = sources
        with pytest.raises(ValueError, match="sources"):
            check_services(plan, files)


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        (('id = "client"', 'id = "other"'), "文件名"),
        (('"reader"', '"bad--name"'), "provider"),
        (('"reader"', '"bad-"'), "provider"),
        (('["run"]', "[]"), "actions"),
        (("schema = 1", "schema = 1.0"), "schema"),
        (("schema = 1", 'schema = 1\nuv_constraints = "lock"'), "uv_constraints"),
    ],
)
def test_offline_definition_errors(tmp_path, change, failure):
    file = tmp_path / "client.toml"
    file.write_text(CLIENT.replace(*change))
    with pytest.raises(ValueError, match=failure):
        load_service(file)


def test_versioned_loaders_preserve_plan_and_reject_foreign_options(tmp_path):
    file = tmp_path / "catalog.toml"
    native = CATALOG.replace("schema = 1", "schema = 2").replace(
        'type = "executable", artifact = "bin", args',
        'artifact = "bin", loader.id = "executable", loader.schema = 1, loader.options.args',
    )
    file.write_text(CATALOG)
    original = resolve_entry(load_service(file))
    file.write_text(native)
    service = load_service(file)
    assert resolve_entry(service) == original
    assert "type" not in service["entry"]
    node = native.replace('"executable"', '"node-script", loader.options.version = ">=20"')
    file.write_text(node)
    assert resolve_entry(load_service(file)) == {
        **original,
        "type": "node-script",
        "node_version": ">=20",
    }
    for invalid in (
        native.replace("loader.schema = 1", "loader.schema = 1.0"),
        native.replace("loader.id", 'type = "executable", loader.id'),
        native.replace("loader.id", 'loader.options.module = "other", loader.id'),
        native.replace("--serve", "--provider-fd=5"),
        node.replace(">=20", "wrong"),
        native.replace("schema = 2", "schema = 1"),
    ):
        file.write_text(invalid)
        with pytest.raises(ValueError, match="catalog.toml"):
            load_service(file)


def test_offline_parser_has_no_runtime_imports(tmp_path):
    file = tmp_path / "catalog.toml"
    file.write_text(CATALOG.replace('type = "executable"', 'type = "node-script"'))
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path;"
            "from ghrah_service_manager.service_contract import load_service;"
            "assert load_service(Path(sys.argv[1]))['entry']['type']=='node-script';"
            "assert not {'ghrah_kernel','mei','ghrah_toolchain'} & sys.modules.keys()",
            file,
        ],
        check=True,
    )


def test_launch_inputs_bound_to_provider_defaults(tmp_path):
    """只能从定义关联的已登记默认制品取得环境申请，替换引用或内容均失败。"""
    from ghrah_service_manager.runtime_plan import _settings

    definition = """kind = "service"
schema = 2
id = "subject"
provider = "project"
service_kind = "project"
entry.artifact = "wheel"
entry.loader = {id = "python-module", schema = 1, options = {module = "example.receiver"}}
schemes.probe = {contract = "example/v1", actions = ["read"]}
config.defaults_artifact = "defaults"
"""
    defaults = 'launch_inputs = {schema = 1, environment = ["GHRAH_SUBJECT_LOG_LEVEL"]}'
    reference = _component(
        tmp_path,
        "ghrah-subject",
        {
            "spec": ("subject.toml", "assets", "ghrah-service", definition),
            "wheel": ("entry.whl", "package", "wheel", "..."),
            "defaults": ("default.toml", "assets", "toml-defaults", defaults),
            "other": ("other.toml", "assets", "toml-defaults", defaults),
        },
    )
    files = ReleaseFiles(tmp_path, {"ghrah-subject": reference})
    base = "components/ghrah-subject/"
    item = {
        "definition": {
            "component": "ghrah-subject",
            "path": base + "subject.toml",
            "id": "subject",
        },
        "provider": "project",
        "kind": "project",
        "entry": {
            "type": "python-module",
            "path": base + "entry.whl",
            "module": "example.receiver",
        },
        "configuration": {"defaults_artifact": base + "default.toml"},
        "schemes": {"probe": {"contract": "example/v1", "actions": ["read"]}},
        "settings": {},
        "bindings": {},
        "imports": {},
        "dependencies": {},
        "projections": [],
    }
    plan = {"services": {"receiver": item}, "templates": {}, "access": []}
    check_services(plan, files)
    owner = {
        "launch": {"module": item["entry"]["module"]},
        "definition": ("ghrah-subject", "subject"),
    }
    assert _settings("receiver", item, owner, files, {}) == {}
    assert owner["launch_keys"] == ("GHRAH_SUBJECT_LOG_LEVEL",)
    item["configuration"]["defaults_artifact"] = base + "other.toml"
    with pytest.raises(ValueError, match="defaults_artifact"):
        check_services(plan, files)
    (tmp_path / base / "default.toml").write_text(defaults + "\n")
    with pytest.raises(ValueError, match="摘要"):
        ReleaseFiles(tmp_path, {"ghrah-subject": reference})
