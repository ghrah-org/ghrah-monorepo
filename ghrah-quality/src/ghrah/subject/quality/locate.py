# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按 Ability 身份定位能力包目录。

前端从 ``/api/v1/ability-package-groups`` 只拿得到身份（``full_name`` / ``version`` /
``skills``），没有文件系统路径；而质量检查的领域入口要求 ``package`` 是真实目录。
本模块是"身份 → 目录"的唯一解析入口：

1. 先查用户安装根 ``<root>/<namespace>/<name>/<version>``；``version`` 缺省时在该
   身份下取目录名最大的版本；
2. 再查随包分发的内置能力树 ``ghrah.builtin_abilities/<目录>/ability.yaml``
   （目录名与身份不必相同，同一身份也可能有多个版本；按定义面 identity 复核，
   ``version`` 缺省时取版本号最大的内置包）。

两条路径都只抛既有错误族：参数/身份问题 :class:`QualityRequestError`，环境/可读性
问题 :class:`QualityUnavailableError`；HTTP 状态码由路由层统一映射。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from ghrah.subject.quality.errors import QualityRequestError, QualityUnavailableError

__all__ = ["locate_ability_package"]

_DEFINITION_FILE = "ability.yaml"
"""能力包定义面文件名（``<包根>/ability.yaml``）。"""

_ABILITY_PATTERN = re.compile(r"^[A-Za-z0-9._-]+(?:\.[A-Za-z0-9._-]+)?$")
"""``namespace.name`` 身份全名：点分两段，字符集与文件系统环境无关。"""

_BUILTIN_PACKAGE = "ghrah.builtin_abilities"
"""随 ghrah-core 分发的内置能力树所在的包。"""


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
    bare = "." not in ability
    searched: list[str] = []
    for root in ability_roots:
        searched.append(str(root))
        located = _locate_under(
            Path(root), namespace=namespace, name=name, version=version, bare=bare
        )
        if located is not None:
            return located
    located = _locate_builtin(namespace=namespace, name=name, version=version, bare=bare)
    if located is not None:
        return located
    searched.append(f"package:{_BUILTIN_PACKAGE}")
    wanted = f"{ability}@{version}" if version is not None else ability
    roots = ", ".join(searched) or "（未配置安装根）"
    raise QualityRequestError(f"找不到能力包 {wanted}；已搜索: {roots}")


def _split_identity(ability: str) -> tuple[str, str]:
    """拆分并校验 ``namespace.name``（也接受裸名）。

    提供裸名是为了兼容 identity 只声明 ``namespace`` 的能力包：这类包在分组接口里
    ``full_name`` 就是一个词（如 ``skill-distiller``），磁盘位置仍是
    ``<root>/<namespace>/<name>/<version>``，且 ``name`` 与 ``namespace`` 相同。

    Raises:
        QualityRequestError: 不符合 ``name`` / ``namespace.name`` 形式，或含路径穿越段
    """

    if not _ABILITY_PATTERN.fullmatch(ability):
        raise QualityRequestError(
            f"ability 必须是 name 或 namespace.name 形式（字符集 [A-Za-z0-9._-]）: {ability!r}"
        )
    if "." in ability:
        namespace, _, name = ability.partition(".")
    else:
        namespace, name = ability, ability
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
    bare: bool,
) -> Path | None:
    """在单个安装根下定位 ``<namespace>/<name>/<version>``；不存在返回 ``None``。

    Raises:
        QualityRequestError: 找到目录但 ``ability.yaml`` 身份与入参不一致
        QualityUnavailableError: 版本目录读不了
    """

    for container in _containers(root, namespace=namespace, name=name):
        if not container.is_dir():
            continue
        if version is None:
            resolved = _latest_version(container)
            if resolved is None:
                continue
        else:
            if not (container / version).is_dir():
                continue
            resolved = version
        package = container / resolved
        try:
            _verify_identity(
                package,
                namespace=None if bare else namespace,
                name=name,
                version=resolved,
            )
        except QualityRequestError:
            # namespace-only 身份允许 name 落在别的 namespace 目录下，逐个候选试完再报错。
            if namespace != name:
                raise
            continue
        return package
    return None


def _containers(root: Path, *, namespace: str, name: str) -> list[Path]:
    """按优先级给出候选容器目录 ``<namespace>/<name>``。

    非裸名只有一种布局；裸名（namespace==name）额外扫一层
    ``<root>/<other>/<name>``，兼容"identity 只有 namespace"的安装结果。
    """

    candidates = [root / namespace / name]
    if namespace == name:
        try:
            children = sorted(entry for entry in root.iterdir() if entry.is_dir())
        except OSError:
            children = []
        candidates.extend(child / name for child in children if child.name != namespace)
    return candidates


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


def _verify_identity(package: Path, *, namespace: str | None, name: str, version: str) -> None:
    """核对包目录 ``ability.yaml`` 的 identity 与入参一致。

    Raises:
        QualityRequestError: 定义面缺失、不可解析，或 identity 与入参不一致
        QualityUnavailableError: 定义面存在但读不了
    """

    definition = package / _DEFINITION_FILE
    identity = _read_identity(definition)
    actual_namespace = _identity_text(identity, "namespace")
    actual_name = _identity_text(identity, "name")
    if actual_name is None:
        # namespace-only 身份：布局约定 name 与 namespace 相同。
        mismatch = name != actual_namespace or (
            namespace is not None and actual_namespace != namespace
        )
    else:
        mismatch = actual_name != name or (namespace is not None and actual_namespace != namespace)
    if mismatch:
        raise QualityRequestError(
            f"能力包身份不匹配: 期望 {namespace}.{name}，"
            f"实际 {actual_namespace}.{actual_name}（{definition}）"
        )
    actual_version = _identity_text(identity, "version")
    if actual_version != version:
        raise QualityRequestError(
            f"能力包版本不匹配: 期望 {version}，实际 {actual_version}（{definition}）"
        )


def _locate_builtin(*, namespace: str, name: str, version: str | None, bare: bool) -> Path | None:
    """在内置能力树里按定义面 identity 定位；目录名不参与匹配。

    同一身份可能有多个版本目录（由不同目录承载），``version`` 缺省时取版本号
    最大的一个；定义面不可解析或缺 ``identity`` 的无关目录直接跳过。

    Raises:
        QualityUnavailableError: 内置树不可读，或定位到的包不是真实目录
    """

    try:
        from ghrah.builtin_abilities import BUILTIN_ROOT
    except (ImportError, OSError) as exc:
        raise QualityUnavailableError(f"内置能力树不可用: {_BUILTIN_PACKAGE}: {exc}") from exc
    tree_root = Path(BUILTIN_ROOT)
    try:
        if not tree_root.is_dir():
            raise QualityUnavailableError(f"内置能力树不可用: {tree_root} 不是目录")
        children = sorted(entry for entry in tree_root.iterdir() if entry.is_dir())
    except OSError as exc:
        raise QualityUnavailableError(f"内置能力树不可用: {tree_root}: {exc}") from exc
    candidates: list[tuple[tuple[int, ...], str, Path]] = []
    for container in children:
        definition = container / _DEFINITION_FILE
        try:
            if not definition.is_file():
                continue
            identity = _read_identity(definition)
        except QualityRequestError, QualityUnavailableError, OSError:
            continue
        actual_namespace = _identity_text(identity, "namespace")
        actual_name = _identity_text(identity, "name")
        if actual_name is None:
            matches = name == actual_namespace and (bare or actual_namespace == namespace)
        else:
            matches = actual_name == name and (bare or actual_namespace == namespace)
        if not matches:
            continue
        actual_version = _identity_text(identity, "version")
        if version is not None and actual_version != version:
            continue
        candidates.append((_version_key(actual_version), container.name, container))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], item[1]))[2]


def _version_key(version: str | None) -> tuple[int, ...]:
    """把版本目录名转成可比较的数字键；非数字段按 0 处理。"""

    if not version:
        return (0,)
    parts: list[int] = []
    for part in re.split(r"[.+-]", version):
        digits = re.match(r"\d+", part)
        parts.append(int(digits.group()) if digits else 0)
    return tuple(parts) or (0,)


def _read_identity(definition: Path) -> Mapping[str, Any]:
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
