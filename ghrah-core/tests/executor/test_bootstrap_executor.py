"""组合根测试：发行配置解析、严格校验与端口装配。"""

from pathlib import Path

import pytest
from ghrah.bootstrap.executor import (
    build_executor_service,
    parse_publishers,
)
from ghrah.entity import LifecycleCommand
from ghrah.legacy.errors import CoreError


def _config(**overrides):
    """返回一份合法的执行器发行配置。"""
    config = {
        "path": "/executor/shell",
        "contract": "shell",
        "packages": [
            {
                "package": "ghrah.shell",
                "version": "0.1.0",
                "digest": "sha256:abc",
                "definition": "/defs/shell.yaml",
                "readonly": ["version"],
                "approvals": {"command": "hitl"},
            }
        ],
    }
    config.update(overrides)
    return config


def test_parse_publishers_builds_trusted_targets_with_optional_approvals() -> None:
    """合法配置解析为受信主体、目标路径、契约和不可变包定义。"""
    registrations = parse_publishers({"shell": _config()})
    assert len(registrations) == 1
    registration = registrations[0]
    assert registration.principal == '["ghrah","shell"]'
    target = registration.target
    assert (target.path, target.contract) == ("/executor/shell", "shell")
    package = target.packages[0]
    assert (package.package, package.version, package.digest) == (
        "ghrah.shell",
        "0.1.0",
        "sha256:abc",
    )
    assert package.definition == "/defs/shell.yaml"
    assert package.readonly == ("version",)
    assert package.approvals == (("command", "hitl"),)


def test_parse_publishers_allows_packages_without_approvals() -> None:
    """approvals 可省略，默认没有需要审批的成员。"""
    config = _config()
    del config["packages"][0]["approvals"]
    package = parse_publishers({"shell": config})[0].target.packages[0]
    assert package.approvals == ()


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (_config(extra=True), "操作参数缺失或含未知字段"),
        (_config(path="executor/shell"), "执行器目标须为绝对命名路径"),
        (_config(packages=[]), "执行器须交付至少一个核定的能力包"),
        (_config(packages=["bad"]), "执行器定义必须使用配置表"),
        (_config(packages=[{"package": "x", "approvals": []}]), "审批成员必须使用配置表"),
        (
            _config(
                packages=[
                    {
                        "package": "x",
                        "version": "1",
                        "digest": "d",
                        "definition": "/x",
                        "readonly": [],
                        "extra": True,
                    }
                ]
            ),
            "操作参数缺失或含未知字段",
        ),
    ],
)
def test_parse_publishers_rejects_malformed_config(config, message) -> None:
    """错误配置失败与旧实现保持相同类型和消息。"""
    with pytest.raises(CoreError) as error:
        parse_publishers({"shell": config})
    assert error.value.code == "INVALID_ARGUMENT"
    assert error.value.args == (message,)


class _Definitions:
    """记录定义读取请求并返回固定原文。"""

    def __init__(self):
        self.paths = []

    def read_bytes(self, path: str) -> bytes:
        """记录路径并返回原文。"""
        self.paths.append(path)
        return b"definition"


class _Tools:
    """只实现装配阶段需要的目录写入与接纳。"""

    def __init__(self):
        self.registered = []
        self.admitted = []

    def register_definition(self, source, raw, *, definition_path):
        """记录核定定义写入。"""
        self.registered.append((source, raw, definition_path))

    def admit(self, instance):
        """记录执行器接纳。"""
        self.admitted.append(instance)
        return True


def test_build_executor_service_wires_definitions_and_catalog() -> None:
    """组合根读取核定定义并装配可处理生命周期命令的服务。"""
    definitions, tools = _Definitions(), _Tools()
    service = build_executor_service(object(), tools, {"shell": _config()}, definitions=definitions)
    assert definitions.paths == ["/defs/shell.yaml"]
    source, raw, definition_path = tools.registered[0]
    assert source.package == "ghrah.shell" and raw == b"definition"
    assert definition_path == Path("/defs/shell.yaml")
    command = LifecycleCommand("admit_executor", '["ghrah","shell"]', "dom", 1)
    assert service.lifecycle(command) is True
    admitted = tools.admitted[0]
    assert (admitted.principal, admitted.domain_id, admitted.generation) == (
        '["ghrah","shell"]',
        "dom",
        1,
    )


def test_delegation_and_static_sources_are_exclusive_and_preserve_policy():
    """受托范围不能同时交付文件，静态制品保留申请和轮次完成配置。"""
    static = _config()
    item = static["packages"][0]
    item.update(requests={"write": "operation_request"}, turn_completion=["finish"])
    delegated = {"path": "/tools", "contract": "tools/v1", "delegation": {"namespaces": ["demo"]}}
    first, second = parse_publishers({"shell": static, "tools": delegated})
    package = first.target.packages[0]
    assert package.requests == (("write", "operation_request"),)
    assert package.turn_completion == ("finish",)
    assert second.target.delegation.namespaces == frozenset({"demo"})
    assert second.target.packages == ()
    for invalid in (
        {"shell": {**static, **delegated}},
        {"shell": static, "duplicate": static},
        {"shell": _config(contract="")},
        {"shell": _config(packages=[{**item, "requests": []}])},
        {"shell": _config(packages=[{**item, "readonly": "version"}])},
        {"shell": _config(packages=[{**item, "turn_completion": [True]}])},
    ):
        with pytest.raises(CoreError) as caught:
            parse_publishers(invalid)
        assert caught.value.code == "INVALID_ARGUMENT"
