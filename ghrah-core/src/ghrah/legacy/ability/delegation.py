"""发行方委派给外部服务的定义范围。只接收有界的 v2 成员数据。"""

import hashlib
import json
import re
from dataclasses import dataclass

from ghrah.legacy.ability.declarations import ComponentAbility
from ghrah.legacy.ability.package.definition import AbilityDefinition, definition_from_data
from ghrah.legacy.ability.records import encode_tool_json
from ghrah.legacy.ability.requests import OPERATION_REQUEST
from ghrah.legacy.errors import CoreError

_NAME = r"[a-z][a-z0-9_-]*"


def _names(values: object, *, packages: bool) -> frozenset[str]:
    pattern = rf"{_NAME}(?:[.]{_NAME})?" if packages else _NAME
    if (
        not isinstance(values, list)
        or not all(isinstance(v, str) and re.fullmatch(pattern, v) for v in values)
        or len(values) != len(set(values))
        or any(v in ("ghrah", "mcp") or v.startswith("mcp.") for v in values)
    ):
        raise CoreError("INVALID_ARGUMENT", "受托命名空间或完整包名无效")
    return frozenset(values)


@dataclass(frozen=True, slots=True)
class DefinitionDelegation:
    """发行方限制登记范围，Core 管理受托服务的执行许可。"""

    contract: str
    namespaces: frozenset[str]
    packages: frozenset[str]

    @classmethod
    def from_config(cls, contract: str, config: dict) -> DefinitionDelegation:
        """从受信服务配置核定范围，ghrah 共享空间仅允许逐包委派。"""
        if (
            not isinstance(contract, str)
            or not contract
            or not isinstance(config, dict)
            or config.keys() - {"namespaces", "packages"}
        ):
            raise CoreError("INVALID_ARGUMENT", "定义委派配置无效")
        namespaces = _names(config.get("namespaces", []), packages=False)
        packages = _names(config.get("packages", []), packages=True)
        if not namespaces and not packages:
            raise CoreError("INVALID_ARGUMENT", "必须明确受托的命名范围")
        return cls(contract, namespaces, packages)

    def prepare(self, principal: str, data: dict) -> tuple[ComponentAbility, AbilityDefinition]:
        """从定义本身提取包身份和全部操作，由 Core 计算原始内容摘要。"""
        if not isinstance(data, dict) or data.get("schema_version") != "2":
            raise CoreError("INVALID_ARGUMENT", "运行时登记需要 v2 定义对象")
        members = data.get("members")
        if not isinstance(members, list) or not members:
            raise CoreError("INVALID_ARGUMENT", "运行时定义缺少成员列表")
        if any(
            not isinstance(member, dict)
            or member.get("ability_type") != "external"
            or member.get("type") != "operation"
            for member in members
        ):
            raise CoreError("ACCESS_DENIED", "委派只允许外部操作成员")
        raw = encode_tool_json(data).encode("utf-8")
        try:
            definition = definition_from_data(json.loads(raw), source=principal)
        except (ValueError, TypeError, AttributeError, RecursionError) as exc:
            raise CoreError("INVALID_ARGUMENT", "组件能力定义无效") from exc
        identity = definition.identity
        if identity.namespace not in self.namespaces and identity.full_name not in self.packages:
            raise CoreError("ACCESS_DENIED", "能力包不在组件受托的命名范围内")
        if definition.origin != "source" or any(
            op.permissions.get("require_hitl") or not op.expose or op.mcp
            for op in definition.operations.values()
        ):
            raise CoreError("ACCESS_DENIED", "委派只允许公开且不依赖旧审批的原生操作")
        readonly = []
        requests = []
        for member, op in definition.operations.items():
            if not op.effects:
                readonly.append(member)
                continue
            if (
                len(set(op.effects)) != len(op.effects)
                or "agent:turn_completion" in op.effects
                or any(not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", name) for name in op.effects)
            ):
                raise CoreError("ACCESS_DENIED", "操作效果重复、无效或由 Core 保留")
            requests.append((member, OPERATION_REQUEST))
        source = ComponentAbility(
            identity.full_name,
            identity.version,
            "sha256:" + hashlib.sha256(raw).hexdigest(),
            principal,
            self.contract,
            tuple(readonly),
            requests=tuple(requests),
        )
        return source, definition
