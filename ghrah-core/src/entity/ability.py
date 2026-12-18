"""能力目录与实例成员池的中性动作名和成员身份规则。"""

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


__all__ = [
    "CATALOG_ACTIONS",
    "MEMBER_KEYS",
    "local_member",
    "package_name",
    "qualified_member",
]
