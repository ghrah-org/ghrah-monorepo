# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Q0 输入装配：读包、定成员、算哈希、写覆盖声明。

这一步在 ``create`` 里**同步**完成：解析与哈希都是毫秒级，先把"这个包根本读不
了"变成可读的输入错误，调用方就不会拿到一个注定失败的 ``check_id``。

三条硬规则：

- 包级哈希覆盖 ``ability.yaml`` + ``operations/`` + ``skills/`` 全量（整树摘要）；
- 成员哈希只覆盖目标成员（正文 + 该成员声明的附件），两者不可互相替代；
- 多成员包必须显式指定 ``skill``，框架不替调用方猜。
"""

from __future__ import annotations

import hashlib
from pathlib import Path, PurePosixPath
from typing import Any

from ghrah.legacy.ability.package.definition import parse_definition
from ghrah.legacy.ability.package.digest import collect_files, tree_digest
from ghrah.legacy.ability.package.errors import ManifestValidationError
from ghrah.legacy.ability.package.paths import PathRuleError
from ghrah.legacy.ability.package.schema_fields import DEFINITION_FILE_NAME
from ghrah.legacy.ability.package.yaml_input import load_yaml
from ghrah.subject.quality.checks import RESERVED_SKILL_CHECKS
from ghrah.subject.quality.errors import QualityInputError
from ghrah.subject.quality.facts import PackageFacts, collect_facts
from ghrah.subject.quality.models import (
    AbilityRef,
    Budget,
    CheckTask,
    Coverage,
    Members,
    SkillRef,
    utc_now,
)

__all__ = ["build_task", "member_digest", "read_definition"]


def read_definition(package: Path) -> tuple[dict[str, Any], Any]:
    """读取并解析 ``ability.yaml``。

    Args:
        package: ability 包根目录

    Returns:
        ``(原始映射, 已校验的定义模型)``

    Raises:
        QualityInputError: 缺定义面、解码失败、契约不满足
    """

    definition_path = package / DEFINITION_FILE_NAME
    if not definition_path.is_file():
        raise QualityInputError(f"能力包缺少 {DEFINITION_FILE_NAME}: {package}")
    try:
        raw_text = definition_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise QualityInputError(f"{DEFINITION_FILE_NAME} 不是 UTF-8 文本: {exc}") from exc
    except OSError as exc:
        raise QualityInputError(f"{DEFINITION_FILE_NAME} 读不出来: {exc}") from exc

    try:
        definition = parse_definition(raw_text, source=str(package))
    except ManifestValidationError as exc:
        raise QualityInputError(f"定义面解析失败: {exc}") from exc
    raw = load_yaml(raw_text)
    if not isinstance(raw, dict):
        raise QualityInputError("定义面不是映射")
    return raw, definition


def _resource_paths(declared: dict[str, Any]) -> list[str]:
    """目标成员声明的全部附件路径（排序后返回，稳定参与哈希）。"""

    paths: list[str] = []
    for role in ("references", "scripts", "assets"):
        resources = declared.get(role) or {}
        if not isinstance(resources, dict):
            continue
        for entry in resources.values():
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                paths.append(entry["path"])
    return sorted(paths)


def member_digest(body_path: str, resource_paths: list[str], files: dict[str, str]) -> str:
    """目标成员的摘要：正文 + 该成员声明的附件。

    缺失文件用 ``sha256:absent`` 占位——摘要仍然确定，且"缺文件"本身会被 S3 报出来，
    不会因为算不出摘要而吞掉问题。

    Args:
        body_path: 正文相对路径
        resource_paths: 附件相对路径（有序）
        files: 整树逐文件摘要

    Returns:
        ``sha256:<hex>``
    """

    digest = hashlib.sha256()
    for relative in [body_path, *resource_paths]:
        normalized = str(PurePosixPath(relative))
        digest.update(f"file\0{normalized}\0{files.get(normalized, 'sha256:absent')}\n".encode())
    return "sha256:" + digest.hexdigest()


def build_task(
    *,
    package: Path,
    skill: str | None = None,
    project_id: str | None = None,
    model_endpoint: str | None = None,
    budget: Budget | None = None,
    check_id: str | None = None,
    created_at: str | None = None,
) -> tuple[CheckTask, PackageFacts]:
    """装配检查任务。

    Args:
        package: ability 包根目录（调用方已确认是目录）
        skill: 目标 skill 成员键；包内只有一个成员时可省略
        project_id: 任务归属的 Project（列表过滤用；与判定无关）
        model_endpoint: 本次检查使用的模型端点名（配置默认值的覆盖）
        budget: 本次检查的预算；``None`` 表示用默认值
        check_id: 指定任务 id（测试用）；``None`` 表示新生成
        created_at: 指定创建时刻（测试用）

    Returns:
        ``(检查任务, 包事实)``

    Raises:
        QualityInputError: 包不可读、契约不满足、成员选择有歧义
    """

    import uuid

    raw, definition = read_definition(package)
    skill_keys = sorted(definition.skills)
    if not skill_keys:
        raise QualityInputError("包内没有 skill 成员（members.skills 为空）")

    if skill is not None:
        if skill not in definition.skills:
            raise QualityInputError(f"包内没有该 skill 成员: {skill!r}")
        target = skill
    elif len(skill_keys) == 1:
        target = skill_keys[0]
    else:
        raise QualityInputError(
            f"包内有多个 skill 成员 {skill_keys}，必须显式指定 target skill",
        )

    try:
        files = collect_files(package)
    except PathRuleError as exc:
        raise QualityInputError(f"包内容不可移植: {exc}") from exc
    except OSError as exc:
        raise QualityInputError(f"包内容读不出来: {exc}") from exc

    described = definition.skills[target]
    body_path = str(PurePosixPath(described.body.path))
    declared = _declared_from_definition(described)
    resources = _resource_paths(declared)

    members = Members(
        operations=sorted(definition.operations),
        skills=skill_keys,
    )
    task = CheckTask(
        check_id=check_id or uuid.uuid4().hex,
        created_at=created_at or utc_now(),
        project_id=project_id,
        ability=AbilityRef(
            full_name=definition.identity.full_name,
            version=definition.identity.version,
            sha256=tree_digest(files),
            path=str(package),
        ),
        target_skill=target,
        skill=SkillRef(
            key=target,
            sha256=member_digest(body_path, resources, files),
            body=body_path,
            references=_role_paths(declared, "references"),
            scripts=_role_paths(declared, "scripts"),
            assets=_role_paths(declared, "assets"),
        ),
        members=members,
        coverage=Coverage(),
        reserved=[item.id for item in RESERVED_SKILL_CHECKS],
        model_endpoint=model_endpoint,
        budget=budget or Budget(),
    )
    facts = collect_facts(
        package=package,
        raw_definition=raw,
        declared=declared,
        files=sorted(files),
    )
    return task, facts


def _declared_from_definition(skill: Any) -> dict[str, Any]:
    """把解析后的成员定义转成取证层使用的声明映射。

    定义面有 v1（``members.skills`` 映射）与 v2（``members`` 列表 + ``data`` 包装）
    两种写法。取证与报告只认归一化后的结构：直接去 raw 里按 v1 形状取值，会让
    v2 包的正文、references/scripts/assets 全部落空（模型只拿到空正文和空事实）。
    """

    dumped = skill.model_dump(mode="json", exclude_none=True)
    return dumped if isinstance(dumped, dict) else {}


def _role_paths(declared: dict[str, Any], role: str) -> list[str]:
    """某一类附件的相对路径（按资源键排序）。"""

    resources = declared.get(role) or {}
    if not isinstance(resources, dict):
        return []
    paths: list[str] = []
    for key in sorted(resources):
        entry = resources[key]
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            paths.append(entry["path"])
    return paths
