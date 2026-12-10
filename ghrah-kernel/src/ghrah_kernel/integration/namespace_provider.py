# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""最小用户态命名服务：按会话绑定的 Scope 解析，挂载不授予目标权限。"""

from copy import deepcopy
from time import monotonic

from ..context import ProviderContext
from ..provider import ProviderFault, ProviderResult
from .grants import issue_grant
from .identity import StaticIdentityConfig


class NamespaceProvider:
    """冻结身份配置，允许受信管理者显式替换挂载；旧句柄不跟随路径漂移。"""

    def __init__(self, identities: StaticIdentityConfig, administrator: str) -> None:
        identities.bind(administrator, None)
        self.identities = identities
        self.administrator = administrator
        self.mounts: dict[str, dict[str, dict | None]] = {
            scope.scope_id: {} for scope in identities.scopes
        }

        self.revisions: dict[str, dict[str, int]] = {scope: {} for scope in self.mounts}
        self.operations: dict[str, dict] = {scope: {} for scope in self.mounts}

    @staticmethod
    def _path(path: str) -> str:
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or any(part in (".", "..") for part in path.split("/"))
            or "\x00" in path
            or "//" in path
        ):
            raise ValueError("名字必须为不含相对跳转的绝对路径")
        return path.rstrip("/") or "/"

    def _scope(self, context: ProviderContext) -> str:
        root = context.provider_object_id
        if root == "root" and context.principal == self.administrator:
            root = context.resolution_scope
        try:
            self.identities.scope(root, context.principal)
        except ValueError as exc:
            raise ProviderFault("ACCESS_DENIED", str(exc), effect="NO_EFFECT") from exc
        if root != context.resolution_scope:
            raise ProviderFault("ACCESS_DENIED", "会话不能切换解析 Scope", effect="NO_EFFECT")
        return root

    def open(self, context: ProviderContext, path: str) -> dict:
        """使用 Kernel 交付的根对象解析；不接受业务参数选择身份或空间。"""
        scope = self._scope(context)
        path = self._path(path)
        if path == "/":
            return {
                "result": "opened",
                "provider_object_id": scope,
                "actions": ["inspect"],
                "grant": issue_grant(
                    context.principal,
                    f"scope:{scope}:{context.principal}",
                    ("inspect",),
                    self.identities.grant_lifetime,
                ),
            }
        mounts = self.mounts[scope]
        for mount in sorted(mounts, key=len, reverse=True):
            if mount == "/" or path == mount or path.startswith(mount + "/"):
                target = mounts[mount]
                if target is None:
                    raise ProviderFault(
                        "PROVIDER_UNAVAILABLE", "Provider 尚不可用", effect="NO_EFFECT"
                    )
                suffix = path if mount == "/" else path[len(mount) :]
                return {
                    "result": "redirect",
                    "scheme_id": target["scheme_id"],
                    "domain_id": target["domain_id"],
                    "path": suffix or "/",
                }
        raise ProviderFault("NOT_FOUND", "当前 Scope 没有该名字", effect="NO_EFFECT")

    def invoke(self, context: ProviderContext, action: str, arguments: dict) -> ProviderResult:
        """管理根可以改挂载，普通主体只查看自己的解析视图。"""
        if action == "inspect":
            scope = self._scope(context)
            return ProviderResult(
                {
                    "scope": scope,
                    "principal": context.principal,
                    "paths": sorted(self.mounts[scope]),
                },
                "NO_EFFECT",
            )
        if context.principal != self.administrator or context.provider_object_id != "root":
            raise ProviderFault("ACCESS_DENIED", "需要受信命名管理根", effect="NO_EFFECT")
        if action not in ("bind", "unbind", "replace_bindings", "binding_result"):
            raise ProviderFault("UNKNOWN_ACTION", "未知命名动作", effect="NO_EFFECT")
        if not isinstance(arguments, dict):
            raise ProviderFault("INVALID_ARGUMENT", "命名动作需要参数对象", effect="NO_EFFECT")
        scope = next(
            (scope for scope in self.identities.scopes if scope.scope_id == arguments.get("scope")),
            None,
        )
        if scope is None:
            raise ProviderFault("INVALID_ARGUMENT", "未知解析 Scope", effect="NO_EFFECT")
        if action in ("replace_bindings", "binding_result"):
            return self._binding_operation(scope, action, arguments)
        path = self._path(arguments["path"])
        if action == "unbind":
            removed = path in self.mounts[scope.scope_id]
            if removed:
                del self.mounts[scope.scope_id][path]
                self._advance(scope.scope_id, path)
            return ProviderResult(
                {"unbound": removed}, "EFFECT_OCCURRED" if removed else "NO_EFFECT"
            )
        self.mounts[scope.scope_id][path] = self._target(scope, arguments["target"])
        self._advance(scope.scope_id, path)
        return ProviderResult({"bound": True}, "EFFECT_OCCURRED")

    def _advance(self, scope: str, path: str) -> None:
        revisions = self.revisions[scope]
        revisions[path] = revisions.get(path, 0) + 1

    @staticmethod
    def _target(scope, target: dict) -> dict:
        fields = ("namespace_id", "scheme_id", "domain_id")
        if not isinstance(target, dict) or any(
            not isinstance(target.get(key), str) or not target[key] for key in fields
        ):
            raise ValueError("挂载必须指定非空命名空间、方案和实例标识")
        if target["namespace_id"] not in scope.namespaces:
            raise ProviderFault("ACCESS_DENIED", "Scope 未配置目标命名空间", effect="NO_EFFECT")
        return {key: target[key] for key in fields}

    def _binding_operation(self, scope, action: str, arguments: dict) -> ProviderResult:
        identifier = arguments.get("operation_id")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 128:
            raise ProviderFault("INVALID_ARGUMENT", "无效的操作 ID", effect="NO_EFFECT")
        now = monotonic()
        results = self.operations[scope.scope_id]
        while results and next(iter(results.values()))[0] <= now:
            del results[next(iter(results))]
        previous = results.get(identifier)
        if action == "binding_result":
            return ProviderResult({"result": previous[2] if previous else None}, "NO_EFFECT")
        if previous is not None:
            if previous[1] != arguments:
                raise ProviderFault(
                    "BINDING_CONFLICT", "操作 ID 已用于不同请求", effect="NO_EFFECT"
                )
            return ProviderResult(previous[2], "NO_EFFECT")
        try:
            revisions = self._replace(scope, arguments.get("changes"))
            result = {"revisions": revisions}
        except (ValueError, ProviderFault) as exc:
            result = {"error": getattr(exc, "code", "INVALID_ARGUMENT"), "message": str(exc)}
        results[identifier] = (now + 60, deepcopy(arguments), result)
        return ProviderResult(result, "EFFECT_OCCURRED" if "revisions" in result else "NO_EFFECT")

    def _replace(self, scope, changes: list[dict]) -> dict[str, int]:
        if not isinstance(changes, list) or not changes:
            raise ValueError("换绑批次须为非空列表")
        before = self.mounts[scope.scope_id]
        mounts = before.copy()
        before_revisions = self.revisions[scope.scope_id]
        revisions = {}
        for change in changes:
            if not isinstance(change, dict) or not {"path", "revision", "target"} <= change.keys():
                raise ValueError("换绑项需要路径、预期修订及目标")
            path = self._path(change["path"])
            if path in revisions:
                raise ValueError(f"换绑路径重复：{path}")
            expected = change["revision"]
            if expected is not None and (type(expected) is not int or expected < 1):
                raise ValueError(f"无效的预期修订：{path}")
            current_domain = (before.get(path) or {}).get("domain_id")
            if before_revisions.get(path) != expected or (
                "domain_id" in change and change["domain_id"] != current_domain
            ):
                raise ProviderFault(
                    "BINDING_CONFLICT", f"挂载身份或修订已变化：{path}", effect="NO_EFFECT"
                )
            target = change["target"]
            if change.get("remove") is True:
                if target is not None:
                    raise ValueError("移除挂载时目标须为空")
                mounts.pop(path, None)
            else:
                mounts[path] = self._target(scope, target) if target is not None else None
            revisions[path] = (expected or 0) + 1
        self.mounts[scope.scope_id] = mounts
        self.revisions[scope.scope_id] = {**before_revisions, **revisions}
        return revisions
