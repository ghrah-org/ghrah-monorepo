"""执行器登记的组合根：把发行版配置和外部适配器装配成 ExecutorService。"""

from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient

from ghrah_core.adapters.catalog.component_tools import ComponentToolsCatalog
from ghrah_core.adapters.fs.definitions import FileDefinitionReader
from ghrah_core.adapters.kernel.executor_runtime import KernelExecutorRuntime
from ghrah_core.entity import PublisherPackage, PublisherRegistration, PublisherTarget
from ghrah_core.legacy.ability.component_tools import ComponentTools
from ghrah_core.legacy.errors import CoreError
from ghrah_core.ports import DefinitionReaderPort
from ghrah_core.service.executor import ExecutorService


def _fields(value: object, *keys: str) -> dict:
    """校验配置表字段形状，保持发行版配置的严格错误语义。"""
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise CoreError("INVALID_ARGUMENT", "操作参数缺失或含未知字段")
    return value


def parse_publishers(publishers: dict) -> tuple[PublisherRegistration, ...]:
    """解析发行版 `executors` 配置为受信执行器主体与包契约。"""
    registrations: list[PublisherRegistration] = []
    for service, item in publishers.items():
        item = _fields(item, "path", "contract", "packages")
        principal = Subject("ghrah", service, "service").ref
        path, contract = item["path"], item["contract"]
        if not isinstance(path, str) or not path.startswith("/"):
            raise CoreError("INVALID_ARGUMENT", "执行器目标须为绝对命名路径")
        if not isinstance(item["packages"], list) or not item["packages"]:
            raise CoreError("INVALID_ARGUMENT", "执行器须交付至少一个核定的能力包")
        packages: list[PublisherPackage] = []
        for package in item["packages"]:
            if not isinstance(package, dict):
                raise CoreError("INVALID_ARGUMENT", "执行器定义必须使用配置表")
            fields = package.copy()
            approvals = fields.pop("approvals", {})
            if not isinstance(approvals, dict):
                raise CoreError("INVALID_ARGUMENT", "审批成员必须使用配置表")
            _fields(fields, "package", "version", "digest", "definition", "readonly")
            packages.append(
                PublisherPackage(
                    package=fields["package"],
                    version=fields["version"],
                    digest=fields["digest"],
                    definition=fields["definition"],
                    readonly=tuple(fields["readonly"]),
                    approvals=tuple(approvals.items()),
                )
            )
        registrations.append(
            PublisherRegistration(
                principal=principal,
                target=PublisherTarget(path=path, contract=contract, packages=tuple(packages)),
            )
        )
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
