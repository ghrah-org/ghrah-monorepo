"""能力目录与实例成员池的中性动作名和成员身份规则。"""

from dataclasses import dataclass

from ghrah.entity.common import InputDTO

CATALOG_ACTIONS = (
    "catalog_list",
    "catalog_groups",
    "catalog_member",
    "catalog_profile",
    "catalog_reload",
)

MEMBER_KEYS = ("namespace", "name", "member", "type", "version", "ability_type", "data")


def package_name(namespace: object, name: object) -> str:
    """从实例记录还原完整能力包名。"""
    left = str(namespace or "")
    right = str(name or "")
    return f"{left}.{right}" if left and right else left or right


def qualified_member(package: str, member: object) -> str:
    """生成目录与实例快照使用的按包限定成员全名。"""
    value = str(member)
    prefix = f"{package}."
    return value if value.startswith(prefix) else prefix + value


def local_member(package: str, member: object) -> str:
    """把目录全名还原为运行时局部键。"""
    value = str(member)
    prefix = f"{package}."
    return value[len(prefix) :] if value.startswith(prefix) else value


@dataclass(frozen=True, slots=True)
class CatalogListInputDTO(InputDTO):
    """读取能力目录列表的输入。"""

    cursor: dict | None = None


@dataclass(frozen=True, slots=True)
class CatalogGroupsInputDTO(InputDTO):
    """读取能力目录分组的输入。"""


@dataclass(frozen=True, slots=True)
class CatalogMemberInputDTO(InputDTO):
    """读取单个目录成员说明的输入。"""

    ref: dict


@dataclass(frozen=True, slots=True)
class CatalogProfileInputDTO(InputDTO):
    """读取能力包或成员配置档的输入。"""

    package: str
    version: str


@dataclass(frozen=True, slots=True)
class CatalogReloadInputDTO(InputDTO):
    """重新装载能力目录的输入。"""

    package: str | None = None
    version: str | None = None


@dataclass(frozen=True, slots=True)
class CatalogImportStatusInputDTO(InputDTO):
    """读取当前导入事务状态的输入。"""


@dataclass(frozen=True, slots=True)
class ImportBeginInputDTO(InputDTO):
    """开始一次能力包导入的输入。"""

    filename: str


@dataclass(frozen=True, slots=True)
class ImportAppendInputDTO(InputDTO):
    """向导入事务追加数据块的输入。"""

    upload_id: str
    data: str


@dataclass(frozen=True, slots=True)
class ImportFinishInputDTO(InputDTO):
    """校验并完成能力包导入的输入。"""

    upload_id: str


@dataclass(frozen=True, slots=True)
class ImportAbortInputDTO(InputDTO):
    """中止并清理能力包导入的输入。"""

    upload_id: str


__all__ = [
    "CATALOG_ACTIONS",
    "MEMBER_KEYS",
    "CatalogGroupsInputDTO",
    "CatalogImportStatusInputDTO",
    "CatalogListInputDTO",
    "CatalogMemberInputDTO",
    "CatalogProfileInputDTO",
    "CatalogReloadInputDTO",
    "ImportAbortInputDTO",
    "ImportAppendInputDTO",
    "ImportBeginInputDTO",
    "ImportFinishInputDTO",
    "local_member",
    "package_name",
    "qualified_member",
]
