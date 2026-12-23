"""模板配置的值约束、规范化和补丁合并。"""

import math
import re
from dataclasses import fields, replace

from ...entity.common import SubjectError
from ...entity.template_config import (
    TEMPLATE_FORMAT,
    ContextPolicy,
    CreateConfig,
    Member,
    Metadata,
    Model,
    PathRequest,
    PermissionRequest,
    Prompt,
    TemplateDetail,
    UpdateConfig,
    ability_package,
    is_endpoint_name,
)


def _require(ok: bool) -> None:
    if not ok:
        raise SubjectError("INVALID_ARGUMENT", "模板身份或配置无效")


def _label(value: str) -> str:
    value = value.strip()
    _require(1 <= len(value) <= 128)
    return value


def _metadata(meta: Metadata) -> Metadata:
    _require(
        len(meta.namespace) <= 100
        and re.fullmatch(r"[a-z][a-z0-9_.]*[a-z0-9]", meta.namespace) is not None
    )
    _require(len(meta.name) <= 100 and re.fullmatch(r"[a-z][a-z0-9_]*", meta.name) is not None)
    _require(len(meta.title) <= 160 and len(meta.description) <= 1000 and len(meta.icon) <= 256)
    _require(len(meta.tags) <= 48)
    return replace(meta, tags=tuple(sorted({_label(tag) for tag in meta.tags})))


def members(items: tuple[Member, ...]) -> tuple[Member, ...]:
    """核对全名、重复成员和每包唯一的精确版本，保留请求顺序。"""
    _require(len(items) <= 300)
    names = set()
    versions = {}
    result = []
    for item in items:
        _require(1 <= len(item.namespace) <= 128 and 1 <= len(item.name) <= 128)
        name = _label(item.member)
        package, _, key = name.rpartition(".")
        _require(bool(key) and package == ability_package(item.namespace, item.name))
        _require(bool(item.version) and item.version == item.version.strip())
        _require(name not in names)
        names.add(name)
        if versions.setdefault(package, item.version) != item.version:
            raise SubjectError("TEMPLATE_VERSION_CONFLICT", "同一能力包在模板中只能使用一个版本")
        result.append(replace(item, member=name))
    return tuple(result)


def _paths(items: tuple[PathRequest, ...]) -> None:
    _require(len(items) <= 300)
    seen = set()
    for item in items:
        _require(bool(item.package) if item.scope == "package" else item.package is None)
        _require(1 <= len(item.workspace_role) <= 128 and 1 <= len(item.subpath) <= 1024)
        path = item.subpath.replace("\\", "/")
        _require(not path.startswith("/") and path[1:2] != ":" and ".." not in path.split("/"))
        key = (item.scope, item.package, item.workspace_role, item.subpath)
        _require(key not in seen)
        seen.add(key)


def _permissions(value: PermissionRequest) -> PermissionRequest:
    _require(len(value.auto_approve) <= 300 and len(value.safe_extra_commands) <= 300)
    pairs = value.safe_extra_sub_commands
    return replace(
        value,
        auto_approve=tuple(map(_label, value.auto_approve)),
        safe_extra_commands=tuple(map(_label, value.safe_extra_commands)),
        safe_extra_sub_commands=None if pairs is None else tuple((_label(k), v) for k, v in pairs),
    )


def normalize(config: CreateConfig) -> CreateConfig:
    """与既有请求语义一致。保留未指定的组、显式空组和成员、路径原顺序。"""
    if config.model and config.model.endpoint_name is not None:
        _require(is_endpoint_name(config.model.endpoint_name))
    if policy := config.context_policy:
        _require(
            policy.max_iterations >= -1
            and math.isfinite(policy.communication_timeout)
            and policy.communication_timeout >= -1
        )
    _paths(config.path_request)
    return replace(
        config,
        metadata=_metadata(config.metadata),
        available_members=members(config.available_members)
        if config.available_members is not None
        else None,
        permission_request=_permissions(config.permission_request)
        if config.permission_request
        else None,
    )


def sorted_members(items: tuple[Member, ...]) -> tuple[Member, ...]:
    """快照按包与成员身份稳定排序。"""
    return tuple(sorted(items, key=lambda m: (m.namespace, m.name, m.member, m.version)))


def initial(config: CreateConfig, template_id: str, now: str) -> TemplateDetail:
    """在请求比对之后将已规范化的配置补齐为首个修订。"""
    return TemplateDetail(
        template_id=template_id,
        revision=1,
        is_latest=True,
        format=TEMPLATE_FORMAT,
        reference_count=0,
        created_at=now,
        updated_at=now,
        archived_at=None,
        metadata=config.metadata,
        model=config.model or Model(),
        prompt=config.prompt or Prompt(),
        context_policy=config.context_policy or ContextPolicy(),
        available_members=sorted_members(config.available_members or ()),
        permission_request=config.permission_request or PermissionRequest(),
        path_request=tuple(
            sorted(
                config.path_request,
                key=lambda p: (p.scope, p.package or "", p.workspace_role, p.subpath),
            )
        ),
    )


def updated(current: TemplateDetail, patch: UpdateConfig, now: str) -> TemplateDetail:
    """只替换非空字段，空数组表示清空，不允许替换模板身份。"""
    _require(any(getattr(patch, f.name) is not None for f in fields(patch)))

    def keep[T](value: T | None, previous: T) -> T:
        return previous if value is None else value

    meta = current.metadata
    config = normalize(
        CreateConfig(
            metadata=replace(
                meta,
                title=keep(patch.title, meta.title),
                description=keep(patch.description, meta.description),
                tags=keep(patch.tags, meta.tags),
                icon=keep(patch.icon, meta.icon),
                deprecated=keep(patch.deprecated, meta.deprecated),
            ),
            model=keep(patch.model, current.model),
            prompt=keep(patch.prompt, current.prompt),
            context_policy=keep(patch.context_policy, current.context_policy),
            available_members=keep(patch.available_members, current.available_members),
            permission_request=keep(patch.permission_request, current.permission_request),
            path_request=keep(patch.path_request, current.path_request),
        )
    )
    return replace(
        initial(config, current.template_id, now),
        revision=current.revision + 1,
        created_at=current.created_at,
    )
