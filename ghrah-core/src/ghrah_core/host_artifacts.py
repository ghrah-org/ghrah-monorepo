"""从受信发行制品读取宿主定义。发布者、契约和端点由装配层另外核定。"""

import tomllib
from hashlib import sha256
from pathlib import Path

from ghrah.errors import CoreError

from .executor_registry import fields


def host_packages(root: Path, *, allowed: frozenset[str]) -> list[dict]:
    """把制品内的相对定义路径和摘要交给通用登记入口。"""
    root = root.resolve(strict=True)
    manifest = (root / "host.toml").resolve(strict=True)
    if not manifest.is_relative_to(root):
        raise CoreError("ACCESS_DENIED", "宿主清单越出核定制品")
    with manifest.open("rb") as stream:
        packages = fields(tomllib.load(stream), "packages")["packages"]
    if not isinstance(packages, list) or not packages:
        raise CoreError("INVALID_ARGUMENT", "宿主制品缺少能力包")
    result = []
    seen = set()
    for item in packages:
        if not isinstance(item, dict):
            raise CoreError("INVALID_ARGUMENT", "宿主包声明必须是对象")
        item.setdefault("approvals", {})
        item.setdefault("requests", {})
        fields(item, "package", "version", "definition", "readonly", "approvals", "requests")
        if not all(isinstance(item[key], str) for key in ("package", "version", "definition")):
            raise CoreError("INVALID_ARGUMENT", "宿主能力包身份或路径无效")
        key = item["package"], item["version"]
        if (
            key in seen
            or not isinstance(item["readonly"], list)
            or not all(isinstance(name, str) for name in item["readonly"])
            or not isinstance(item["requests"], dict)
            or not all(isinstance(kind, str) for kind in item["requests"].values())
            or not isinstance(item["approvals"], dict)
            or not all(isinstance(kind, str) for kind in item["approvals"].values())
        ):
            raise CoreError("INVALID_ARGUMENT", "重复包版本或无效只读成员列表")
        seen.add(key)
        relative = Path(item["definition"])
        if item["package"] not in allowed or relative.is_absolute() or ".." in relative.parts:
            raise CoreError("ACCESS_DENIED", "宿主能力包或路径未获装配授权")
        path = (root / relative).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise CoreError("ACCESS_DENIED", "能力定义越出核定制品")
        result.append(
            {
                **item,
                "definition": str(path),
                "digest": "sha256:" + sha256(path.read_bytes()).hexdigest(),
            }
        )
    return result
