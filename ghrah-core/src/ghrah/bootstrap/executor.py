"""执行器登记的组合根：把发行版配置和外部适配器装配成 ExecutorService。"""

from ghrah.adapters.catalog.component_tools import ComponentToolsCatalog
from ghrah.adapters.fs.definitions import FileDefinitionReader
from ghrah.adapters.kernel.executor_runtime import KernelExecutorRuntime
from ghrah.entity import (
    PublisherPackage,
    PublisherRegistration,
    PublisherTarget,
)
from ghrah.entity.executor import DelegationScope, require_fields
from ghrah.legacy.ability.component_tools import ComponentTools
from ghrah.legacy.ability.delegation import DefinitionDelegation
from ghrah.legacy.errors import CoreError
from ghrah.ports import DefinitionReaderPort
from ghrah.service.executor import ExecutorService
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient


def executor_principal(service: str) -> str:
    """按 Kernel 受信签发域构造服务主体。"""
    if not isinstance(service, str) or not service:
        raise CoreError("INVALID_ARGUMENT", "执行器服务标识无效")
    return Subject("ghrah", service, "service").ref


def _names(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(name, str) and name for name in value):
        raise CoreError("INVALID_ARGUMENT", f"{label}成员必须使用名称列表")
    return tuple(value)


def _kinds(value: object, label: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict) or not all(
        isinstance(v, str) and v for pair in value.items() for v in pair
    ):
        raise CoreError("INVALID_ARGUMENT", f"{label}成员必须使用配置表")
    return tuple(value.items())


def _package(package: object) -> PublisherPackage:
    if not isinstance(package, dict):
        raise CoreError("INVALID_ARGUMENT", "执行器定义必须使用配置表")
    item = package.copy()
    approvals = _kinds(item.pop("approvals", {}), "审批")
    requests = _kinds(item.pop("requests", {}), "申请")
    completion = _names(item.pop("turn_completion", []), "轮次完成")
    require_fields(item, "package", "version", "digest", "definition", "readonly")
    if not all(
        isinstance(item[key], str) and item[key]
        for key in ("package", "version", "digest", "definition")
    ):
        raise CoreError("INVALID_ARGUMENT", "执行器包身份、摘要或定义路径无效")
    return PublisherPackage(
        package=item["package"],
        version=item["version"],
        digest=item["digest"],
        definition=item["definition"],
        readonly=_names(item["readonly"], "只读"),
        approvals=approvals,
        requests=requests,
        turn_completion=completion,
    )


def parse_publishers(publishers: dict) -> tuple[PublisherRegistration, ...]:
    """核准静态能力包或委派定义范围，二者不能混用。"""
    if not isinstance(publishers, dict):
        raise CoreError("INVALID_ARGUMENT", "执行器配置必须使用服务表")
    registrations = []
    seen = set()
    for service, item in publishers.items():
        principal = executor_principal(service)
        delegated = isinstance(item, dict) and "delegation" in item
        require_fields(item, "path", "contract", "delegation" if delegated else "packages")
        path, contract = item["path"], item["contract"]
        if not isinstance(path, str) or not path.startswith("/"):
            raise CoreError("INVALID_ARGUMENT", "执行器目标须为绝对命名路径")
        if not isinstance(contract, str) or not contract:
            raise CoreError("INVALID_ARGUMENT", "执行器契约无效")
        if delegated:
            scope = DefinitionDelegation.from_config(contract, item["delegation"])
            target = PublisherTarget(
                path, contract, (), DelegationScope(scope.namespaces, scope.packages)
            )
        else:
            if not isinstance(item["packages"], list) or not item["packages"]:
                raise CoreError("INVALID_ARGUMENT", "执行器须交付至少一个核定的能力包")
            packages = tuple(_package(package) for package in item["packages"])
            for package in packages:
                identity = package.package, package.version
                if identity in seen:
                    raise CoreError("INVALID_ARGUMENT", "执行器包版本重复配置")
                seen.add(identity)
            target = PublisherTarget(path, contract, packages)
        registrations.append(PublisherRegistration(principal, target))
    return tuple(registrations)


def build_executor_service(
    caller: KernelClient,
    registry: ComponentTools,
    publishers: dict,
    *,
    definitions: DefinitionReaderPort | None = None,
) -> ExecutorService:
    """构造执行器登记服务；测试可替换定义读取端口。"""
    return ExecutorService(
        catalog=ComponentToolsCatalog(registry),
        runtime=KernelExecutorRuntime(caller),
        definitions=definitions if definitions is not None else FileDefinitionReader(),
        publishers=parse_publishers(publishers),
    )
