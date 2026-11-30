# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按 Ability 身份定位能力包目录。

前端从 ``/api/v1/ability-package-groups`` 只拿得到身份（``full_name`` / ``version`` /
``skills``），没有文件系统路径；而质量检查的领域入口要求 ``package`` 是真实目录。
本模块是"身份 → 目录"的唯一解析入口：

1. 先查用户安装根 ``<root>/<namespace>/<name>/<version>``；``version`` 缺省时在该
   身份下取目录名最大的版本；
2. 再查随包分发的内置能力树 ``ghrah.ability.builtin/<name>/ability.yaml``
   （内置树按 ``name`` 放、不带 ``namespace``，所以还要用定义面 identity 复核）。

两条路径都只抛既有错误族：参数/身份问题 :class:`QualityRequestError`，环境/可读性
问题 :class:`QualityUnavailableError`；HTTP 状态码由路由层统一映射。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

import yaml
from ghrah.quality.errors import QualityRequestError, QualityUnavailableError

__all__ = ["locate_ability_package"]

_DEFINITION_FILE = "ability.yaml"
"""能力包定义面文件名（``<包根>/ability.yaml``）。"""

_ABILITY_PATTERN = re.compile(r"^[A-Za-z0-9._-]+\.[A-Za-z0-9._-]+$")
"""``namespace.name`` 身份全名：点分两段，字符集与文件系统环境无关。"""

_BUILTIN_PACKAGE = "ghrah.ability.builtin"
"""内置能力树所在的包（与 ``ghrah.ability.loading.ability_roots`` 同一口径）。"""


def locate_ability_package(
    ability: str,
    version: str | None,
    *,
    ability_roots: tuple[Path, ...] = (),
) -> Path:
    """按 ``namespace.name`` 身份定位能力包目录。

    Args:
        ability: Ability 身份全名（``namespace.name``）
        version: 目标版本；``None`` 表示在安装根里取该身份的最大版本目录
        ability_roots: 用户安装根；每项下是 ``<namespace>/<name>/<version>``

    Returns:
        能力包根目录（含 ``ability.yaml`` 的真实目录）

    Raises:
        QualityRequestError: 身份格式非法、包不存在，或定义面身份与入参不一致
        QualityUnavailableError: 定义面不可读，或内置包不是真实目录（zip/egg 安装）
    """

    namespace, name = _split_identity(ability)
    searched: list[str] = []
    for root in ability_roots:
        searched.append(str(root))
        located = _locate_under(Path(root), namespace=namespace, name=name, version=version)
        if located is not None:
            return located
    located = _locate_builtin(namespace=namespace, name=name, version=version)
    if located is not None:
        return located
    searched.append(f"package:{_BUILTIN_PACKAGE}")
    wanted = f"{ability}@{version}" if version is not None else ability
    roots = ", ".join(searched) or "（未配置安装根）"
    raise QualityRequestError(f"找不到能力包 {wanted}；已搜索: {roots}")


def _split_identity(ability: str) -> tuple[str, str]:
    """拆分并校验 ``namespace.name``。

    Raises:
        QualityRequestError: 不符合 ``namespace.name`` 形式，或含路径穿越段
    """

    if not _ABILITY_PATTERN.fullmatch(ability):
        raise QualityRequestError(
            f"ability 必须是 namespace.name 形式（字符集 [A-Za-z0-9._-]）: {ability!r}"
        )
    namespace, _, name = ability.partition(".")
    if not _is_path_segment(namespace) or not _is_path_segment(name):
        raise QualityRequestError(f"ability 含非法路径段: {ability!r}")
    return namespace, name


def _is_path_segment(segment: str) -> bool:
    """目录段既不能为空，也不能是 ``.`` / ``..``（避免身份注入路径穿越）。"""

    return bool(segment) and segment not in {".", ".."}


def _locate_under(
    root: Path,
    *,
    namespace: str,
    name: str,
    version: str | None,
) -> Path | None:
    """在单个安装根下定位 ``<namespace>/<name>/<version>``；不存在返回 ``None``。

    Raises:
        QualityRequestError: 找到目录但 ``ability.yaml`` 身份与入参不一致
        QualityUnavailableError: 版本目录读不了
    """

    container = root / namespace / name
    if not container.is_dir():
        return None
    if version is None:
        resolved = _latest_version(container)
        if resolved is None:
            return None
    else:
        if not (container / version).is_dir():
            return None
        resolved = version
    package = container / resolved
    _verify_identity(package, namespace=namespace, name=name, version=resolved)
    return package


def _latest_version(container: Path) -> str | None:
    """取容器下目录名最大的版本目录；没有子目录返回 ``None``。

    Raises:
        QualityUnavailableError: 容器目录存在但无法枚举
    """

    try:
        versions = sorted(entry.name for entry in container.iterdir() if entry.is_dir())
    except OSError as exc:
        raise QualityUnavailableError(f"无法读取能力安装目录 {container}: {exc}") from exc
    return versions[-1] if versions else None


def _verify_identity(package: Path, *, namespace: str, name: str, version: str) -> None:
    """核对包目录 ``ability.yaml`` 的 identity 与入参一致。

    Raises:
        QualityRequestError: 定义面缺失、不可解析，或 identity 与入参不一致
        QualityUnavailableError: 定义面存在但读不了
    """

    definition = package / _DEFINITION_FILE
    identity = _read_identity(definition)
    actual_namespace = _identity_text(identity, "namespace")
    actual_name = _identity_text(identity, "name")
    if actual_namespace != namespace or actual_name != name:
        raise QualityRequestError(
            f"能力包身份不匹配: 期望 {namespace}.{name}，"
            f"实际 {actual_namespace}.{actual_name}（{definition}）"
        )
    actual_version = _identity_text(identity, "version")
    if actual_version != version:
        raise QualityRequestError(
            f"能力包版本不匹配: 期望 {version}，实际 {actual_version}（{definition}）"
        )


def _locate_builtin(*, namespace: str, name: str, version: str | None) -> Path | None:
    """在内置能力树里按 ``name`` 定位；定义面 identity 不匹配视为不存在。

    Raises:
        QualityUnavailableError: 内置树不可读，或定位到的包不是真实目录
            （zip/egg 安装下 ``Traversable`` 不能当 ``Path`` 用）
    """

    try:
        tree = resources.files(_BUILTIN_PACKAGE)
        container = tree.joinpath(name)
        definition = container.joinpath(_DEFINITION_FILE)
        exists = definition.is_file()
    except (ModuleNotFoundError, OSError) as exc:
        raise QualityUnavailableError(f"内置能力树不可用: {_BUILTIN_PACKAGE}: {exc}") from exc
    if not exists:
        return None
    identity = _read_identity(definition)
    matches = (
        _identity_text(identity, "namespace") == namespace
        and _identity_text(identity, "name") == name
    )
    if not matches:
        return None
    if version is not None and _identity_text(identity, "version") != version:
        return None
    if not isinstance(container, Path):
        raise QualityUnavailableError(
            f"内置能力包不是真实目录（zip/egg 安装不支持按路径检出）: {_BUILTIN_PACKAGE}/{name}"
        )
    return container


def _read_identity(definition: Traversable) -> Mapping[str, Any]:
    """读定义面的 ``identity`` 段（只做身份核对，不展开成员契约）。

    Raises:
        QualityRequestError: 文件缺失、不是合法 YAML，或没有 ``identity`` 映射
        QualityUnavailableError: 文件存在但读不了（编码/权限/IO 故障）
    """

    try:
        exists = definition.is_file()
    except OSError as exc:
        raise QualityUnavailableError(f"无法访问能力包定义面 {definition}: {exc}") from exc
    if not exists:
        raise QualityRequestError(f"能力包缺少 {_DEFINITION_FILE}: {definition}")
    try:
        raw = definition.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise QualityUnavailableError(f"无法读取能力包定义面 {definition}: {exc}") from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise QualityRequestError(f"能力包定义面不是合法 YAML: {definition}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise QualityRequestError(f"能力包定义面缺少 identity: {definition}")
    identity = data.get("identity")
    if not isinstance(identity, Mapping):
        raise QualityRequestError(f"能力包定义面缺少 identity: {definition}")
    return identity


def _identity_text(identity: Mapping[str, Any], key: str) -> str | None:
    """取 identity 字段的文本形态；缺省或非标量返回 ``None``。"""

    value = identity.get(key)
    if value is None or isinstance(value, (dict, list)):
        return None
    return str(value)
