"""按安装摘要装配 v0.2 Python Operation。"""

import asyncio
import builtins
import hashlib
import inspect
import sys
from collections.abc import Callable
from types import ModuleType

from ghrah.legacy.ability.execution.execution_services import ExecutionServices
from ghrah.legacy.ability.execution.invocation import (
    HostInvocation,
    InvocationIdentity,
    MemberReference,
    OperationCall,
    SdkInvocation,
    SourceTool,
)
from ghrah.legacy.ability.execution.trust import ExecutablePin
from ghrah.legacy.ability.records import JsonValue, ToolRef
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.errors import CoreError
from ghrah.legacy.types.results import ActionOutcome, ActionResult
from pydantic import BaseModel, ValidationError

from .definition import OperationDefinition
from .operation_schema import strip_schema_metadata
from .sources import PackageVersion

# 仅兼容旧包开发接口的绝对 from 导入，宿主本身不注册旧模块名。
_OPERATION_IMPORTS = {
    "ghrah.types.results": "ghrah.legacy.types.results",
    "ghrah.ability.execution.invocation": "ghrah.legacy.ability.execution.invocation",
    "ghrah.ability.execution.execution_services": (
        "ghrah.legacy.ability.execution.execution_services"
    ),
}


class InstalledRuntime:
    """由 Core 装配已安装代码，隔离不同包和版本的 Python 模块名。"""

    def __init__(
        self, agent_name: Callable[[str], str], readonly: frozenset[ExecutablePin] = frozenset()
    ) -> None:
        self._agent_name = agent_name
        self._readonly = readonly
        self._modules: dict[tuple[str, str], ModuleType] = {}
        self._names: set[str] = set()

    def close(self) -> None:
        """释放由这个宿主加载的包模块。"""
        for name in self._names:
            sys.modules.pop(name, None)
        self._names.clear()
        self._modules.clear()

    def permits(
        self, version: PackageVersion, ref: ToolRef, operation: OperationDefinition
    ) -> bool:
        """核对部署许可和只读契约，许可缺失时不加载 Python。"""
        return bool(
            version.digest
            and ExecutablePin(ref, version.digest) in self._readonly
            and operation.entry is not None
            and not operation.effects
            and not operation.resources.get("paths")
            and not any(operation.permissions.values())
        )

    def handler(
        self, version: PackageVersion, ref: ToolRef, operation: OperationDefinition
    ) -> SourceTool | None:
        """为受信本地 Operation 装配同一精确版本的运行端口。"""
        if not self.permits(version, ref, operation):
            return None
        assert operation.entry is not None
        relative = operation.entry.path
        assert version.digest is not None
        digest = version.digest

        async def invoke(
            run: AgentRun,
            arguments: dict[str, JsonValue],
            invocation: HostInvocation | SdkInvocation,
        ) -> JsonValue:
            if not version.available():
                raise CoreError("TOOL_UNAVAILABLE", "安装版本已撤回或摘要已改变")
            invocation.authorize()
            try:
                module = self._operation(version, relative, operation)
            except (ValueError, OSError, ImportError, SyntaxError) as exc:
                raise CoreError("TOOL_UNAVAILABLE", "已安装 Operation 入口无效") from exc
            try:
                checked = module.Input.model_validate(arguments).model_dump(mode="json")
            except ValidationError as exc:
                raise CoreError("INVALID_ARGUMENT", "Operation 入参不符合已安装定义") from exc
            call = OperationCall(
                member=MemberReference(
                    instance_id=version.full_name,
                    alias=version.name or version.namespace,
                    member=ref.member,
                    version_digest=digest,
                ),
                arguments=checked,
                tool_call_id=invocation.call_id,
                identity=InvocationIdentity(
                    agent=run.agent_id,
                    run=run.instance_id,
                    agent_name=self._agent_name(run.agent_id),
                ),
                arguments_prepared=True,
            )
            try:
                async with asyncio.timeout(operation.execution.timeout_ms / 1000):
                    invocation.authorize()
                    result = await module.execute(call, ExecutionServices())
                if (
                    not isinstance(result, ActionResult)
                    or result.outcome is not ActionOutcome.SUCCESS
                ):
                    raise CoreError("TOOL_FAILED", "已安装 Operation 没有返回成功结果")
                return module.Output.model_validate(result.data).model_dump(mode="json")
            except TimeoutError as exc:
                raise CoreError("TOOL_TIMEOUT", "Operation 执行超时") from exc
            except ValidationError as exc:
                raise CoreError("TOOL_FAILED", "Operation 结果不符合已安装定义") from exc

        return invoke

    def _operation(
        self, version: PackageVersion, relative: str, operation: OperationDefinition
    ) -> ModuleType:
        token = hashlib.sha256(f"{id(self)}:{version.root}:{version.digest}".encode()).hexdigest()
        key = (token, relative)
        if key in self._modules:
            return self._modules[key]
        namespace = f"_ghrah_ability_{token}.operations"
        module = self._source_module(version, namespace, relative)
        try:
            _validate_entry(module, operation)
        except ValueError:
            sys.modules.pop(module.__name__, None)
            raise
        self._modules[key] = module
        return module

    def _source_module(self, version: PackageVersion, namespace: str, relative: str) -> ModuleType:
        key = relative.removeprefix("operations/").removesuffix(".py")
        name = f"{namespace}.{key}"
        if name in sys.modules:
            return sys.modules[name]
        module = ModuleType(name)
        assert version.root is not None
        module.__file__ = str(version.root / relative)
        module.__package__ = namespace

        def import_local(imported, globals=None, locals=None, fromlist=(), level=0):
            if level == 0 and fromlist:
                imported = _OPERATION_IMPORTS.get(imported, imported)
            helper = f"operations/{imported}.py"
            if level in {0, 1} and imported.startswith("_") and helper in (version.files or {}):
                return self._source_module(version, namespace, helper)
            if level == 1 and not imported and fromlist:
                members = ModuleType(namespace)
                for item in fromlist:
                    setattr(
                        members,
                        item,
                        self._source_module(version, namespace, f"operations/{item}.py"),
                    )
                return members
            return builtins.__import__(imported, globals, locals, fromlist, level)

        module.__dict__["__builtins__"] = {**vars(builtins), "__import__": import_local}
        sys.modules[name] = module
        self._names.add(name)
        try:
            exec(compile(version.read(relative), module.__file__, "exec"), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise
        return module


def _validate_entry(module: ModuleType, operation: OperationDefinition) -> None:
    execute = getattr(module, "execute", None)
    if not inspect.iscoroutinefunction(execute):
        raise ValueError("外部 Operation 必须定义 async execute(call, services)")
    parameters = inspect.signature(execute).parameters
    if list(parameters) != ["call", "services"] or any(
        p.kind not in {p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD} for p in parameters.values()
    ):
        raise ValueError("Operation 入口必须为 execute(call, services)")
    for name, schema in (("Input", operation.input_schema), ("Output", operation.output_schema)):
        model = getattr(module, name, None)
        if not isinstance(model, type) or not issubclass(model, BaseModel):
            raise ValueError(f"Operation 的 {name} 必须是 BaseModel")
        if strip_schema_metadata(model.model_json_schema()) != schema:
            raise ValueError(f"Operation 的 {name} 与安装声明不一致")
