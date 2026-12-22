"""旧 Kernel 入口兼容门面测试：参数翻译后交由执行器服务处理。"""

from types import SimpleNamespace

import pytest
from ghrah.executor_registry import (
    ExecutorRegistry,
    tool_ref,
)
from ghrah.legacy.ability.component_tools import ExecutorInstance as NativeInstance
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.errors import CoreError

PRINCIPAL = '["ghrah","shell"]'


def _publishers(tmp_path):
    """提供发行配置，定义文件使用测试临时目录。"""
    definition = tmp_path / "shell.yaml"
    definition.write_bytes(b"definition")
    return {
        "shell": {
            "path": "/executor/shell",
            "contract": "shell",
            "packages": [
                {
                    "package": "ghrah.shell",
                    "version": "0.1.0",
                    "digest": "sha256:abc",
                    "definition": str(definition),
                    "readonly": [],
                }
            ],
        }
    }


class _Caller:
    """登记阶段只需要打开并关闭探测句柄。"""

    def __init__(self):
        self.opened = []
        self.closed = []

    async def open_receipt(self, path, *, actions):
        """返回正确域与契约的句柄。"""
        self.opened.append((path, actions))
        return {"handle_id": "probe", "domain_id": "dom", "contract": "shell"}

    async def close(self, handle):
        """记录探测句柄关闭。"""
        self.closed.append(handle)


class _Tools:
    """记录门面经适配器传给组件目录的调用。"""

    def __init__(self):
        self.admitted_calls = []
        self.withdrawn_calls = []
        self.registered = []

    def admitted(self, principal):
        """仅接纳发行配置中的主体。"""
        return NativeInstance(principal, "dom", 1) if principal == PRINCIPAL else None

    def revision(self, instance):
        """初次登记的版本为零。"""
        return 0

    def requires_plan(self, ref):
        """测试成员均不需要审批。"""
        return False

    def register_definition(self, source, raw, *, definition_path):
        """登记核定的组件定义。"""
        self.registered.append((source.package, raw))

    def register(self, instance, contract, refs, execute, plan):
        """记录组件目录登记结果。"""
        self.registered.append((instance.principal, contract, refs, plan))
        return True

    def admit(self, instance):
        """记录接纳。"""
        self.admitted_calls.append((instance.principal, instance.domain_id, instance.generation))
        return True

    def withdraw(self, instance):
        """记录撤回。"""
        self.withdrawn_calls.append((instance.principal, instance.domain_id, instance.generation))
        return True


@pytest.mark.asyncio
async def test_registry_facade_delegates_lifecycle_and_register(tmp_path) -> None:
    """旧入口参数被正确翻译为服务命令并委托组件目录。"""
    caller, tools = _Caller(), _Tools()
    registry = ExecutorRegistry(caller, tools, _publishers(tmp_path))
    assert tools.registered[0] == ("ghrah.shell", b"definition")

    assert registry.lifecycle(
        "admit_executor", {"service": "shell", "domain_id": "dom", "generation": 1}
    )
    assert registry.lifecycle(
        "withdraw_executor", {"service": "shell", "domain_id": "dom", "generation": 2}
    )
    assert tools.admitted_calls == [(PRINCIPAL, "dom", 1)]
    assert tools.withdrawn_calls == [(PRINCIPAL, "dom", 2)]

    context = SimpleNamespace(principal=PRINCIPAL, caller_domain_id="dom")
    args = {
        "contract": "shell",
        "refs": [{"package": "ghrah.shell", "version": "0.1.0", "member": "command"}],
    }
    assert await registry.register(context, args) == {"changed": True}
    assert caller.opened == [("/executor/shell", ["execute"])]
    assert caller.closed == ["probe"]
    principal, contract, refs, plan = tools.registered[1]
    assert principal == PRINCIPAL and contract == "shell"
    assert [(ref.package, ref.version, ref.member) for ref in refs] == [
        ("ghrah.shell", "0.1.0", "command")
    ]
    assert plan is None


@pytest.mark.asyncio
async def test_registry_facade_rejects_malformed_arguments(tmp_path) -> None:
    """参数形状与引用字段错误保持类型化 INVALID_ARGUMENT。"""
    registry = ExecutorRegistry(_Caller(), _Tools(), _publishers(tmp_path))
    context = SimpleNamespace(principal=PRINCIPAL, caller_domain_id="dom")
    with pytest.raises(CoreError) as error:
        registry.lifecycle("admit_executor", {"service": "shell"})
    assert error.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as error:
        await registry.register(context, {"contract": "shell", "refs": "bad"})
    assert error.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as error:
        await registry.register(context, {"contract": "shell", "refs": [{"package": "x"}]})
    assert error.value.code == "INVALID_ARGUMENT"


def test_legacy_tool_ref_helper_returns_catalog_identity() -> None:
    """兼容门面继续提供 Workspace 等旧调用方引用的 tool_ref 转换。"""
    assert tool_ref({"package": "ghrah.fs", "version": "0.2.0", "member": "read_file"}) == ToolRef(
        "ghrah.fs", "0.2.0", "read_file"
    )
    with pytest.raises(CoreError) as error:
        tool_ref({"package": "ghrah.fs"})
    assert error.value.code == "INVALID_ARGUMENT"
