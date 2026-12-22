"""核验发行组件的来源，生成派发所需的操作契约。"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from ghrah.legacy.ability.catalog import AbilityCatalog
from ghrah.legacy.ability.host import HostOffer
from ghrah.legacy.ability.package.definition import AbilityDefinition, parse_definition
from ghrah.legacy.ability.package.digest import tree_digest
from ghrah.legacy.ability.package.sources import PackageVersion
from ghrah.legacy.ability.records import AbilityPackage, ToolRef, ToolSpec
from ghrah.legacy.ability.requests import OPERATION_REQUEST
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry


@dataclass(frozen=True, slots=True)
class ComponentAbility:
    """发行版核定的包身份、原始摘要、宿主契约和受管执行方式。"""

    package: str
    version: str
    digest: str
    principal: str
    contract: str
    readonly: tuple[str, ...]
    approvals: tuple[tuple[str, str], ...] = ()
    turn_completion: tuple[str, ...] = ()
    requests: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class OperationContract:
    """注册表派发时需要核对的来源、结果类型和执行约束。"""

    principal: str
    contract: str
    output: Draft202012Validator
    timeout: float
    approval_kind: str | None
    local: bool = False
    dispatch: bool = False
    turn_completion: bool = False
    request_kind: str | None = None
    effectful: bool = False


def read_component(raw: bytes, package: str) -> AbilityDefinition:
    """从预装制品解析能力定义。"""
    try:
        return parse_definition(raw.decode("utf-8"), source=package)
    except (ValueError, yaml.YAMLError, TypeError, RecursionError) as exc:
        raise CoreError("INVALID_ARGUMENT", "组件能力定义无效") from exc


def prepare_component(
    source: ComponentAbility, definition: AbilityDefinition, definition_path: Path | None
) -> tuple[AbilityPackage, str, dict[ToolRef, OperationContract], PackageVersion]:
    """校验组件提供的原始定义、成员及审批方式，返回目录指纹与版本。"""
    digest = source.digest
    if not isinstance(source.principal, str) or source.principal.startswith("local:"):
        raise CoreError("ACCESS_DENIED", "组件不能认领本地宿主身份")
    if not source.principal or not isinstance(source.contract, str) or not source.contract:
        raise CoreError("INVALID_ARGUMENT", "能力定义缺少执行宿主身份或契约")
    identity = definition.identity
    if (identity.full_name, identity.version) != (source.package, source.version):
        raise CoreError("ACCESS_DENIED", "能力定义与发行版核定的包或版本不符")
    if definition.origin != "source" or identity.namespace == "mcp":
        raise CoreError("ACCESS_DENIED", "组件不能认领 MCP 快照身份")
    specs = [
        ToolSpec(key, op.description, op.input_schema)
        for key, op in definition.operations.items()
        if op.expose
    ]
    specs.extend(ToolSpec(key, skill.description) for key, skill in definition.skills.items())
    definitions = {}
    approved = dict(source.approvals)
    requests = dict(source.requests)
    names = (
        *source.readonly,
        *(member for member, _ in source.approvals),
        *(member for member, _ in source.requests),
        *source.turn_completion,
    )
    if not names or len(set(names)) != len(names):
        raise CoreError("INVALID_ARGUMENT", "受管成员为空或重复")
    for member in names:
        ref = ToolRef(source.package, source.version, member)
        operation = definition.operations.get(member)
        approval_kind = approved.get(member)
        request_kind = requests.get(member)
        if member in requests:
            identifier(request_kind, "申请类型")
        completion = member in source.turn_completion
        if member in approved:
            identifier(approval_kind, "审批类型")
        if (
            operation is None
            or not operation.expose
            or operation.mcp is not None
            or approval_kind == OPERATION_REQUEST
            or (completion and operation.effects != ["agent:turn_completion"])
            or (completion and operation.permissions.get("require_hitl"))
            or (not completion and "agent:turn_completion" in operation.effects)
            or (
                request_kind is None
                and bool(operation.effects) != (approval_kind is not None or completion)
            )
            or (
                request_kind is not None
                and (
                    operation.permissions.get("require_hitl")
                    or operation.input_schema.get("type") != "object"
                    or not isinstance(operation.input_schema.get("properties", {}), dict)
                    or "request_reason" in operation.input_schema.get("properties", {})
                )
            )
            or (approval_kind is not None and operation.permissions.get("require_hitl") is not True)
        ):
            raise CoreError("INVALID_ARGUMENT", "成员定义与核定的执行方式不符")
        try:
            Draft202012Validator.check_schema(operation.input_schema)
            Draft202012Validator.check_schema(operation.output_schema)
        except SchemaError as exc:
            raise CoreError("INVALID_ARGUMENT", "组件能力成员的输入或结果契约无效") from exc
        definitions[ref] = OperationContract(
            source.principal,
            source.contract,
            Draft202012Validator(operation.output_schema, registry=Registry()),
            operation.execution.timeout_ms / 1000,
            approval_kind,
            turn_completion=completion,
            request_kind=request_kind,
            effectful=bool(operation.effects) and not completion,
        )
    package = AbilityPackage(source.package, source.version, tuple(specs))
    # Pin 发版确认的原始定义与宿主，目录重开后仍拒绝同版本换内容或换来源。
    binding = json.dumps(
        [
            digest,
            source.principal,
            source.contract,
            sorted(source.readonly),
            sorted(source.approvals),
            # 保留既有组件的目录指纹。
            *([sorted(source.turn_completion)] if source.turn_completion else []),
            *([{"requests": sorted(source.requests)}] if source.requests else []),
        ]
    )
    fingerprint = f"sha256:{hashlib.sha256(binding.encode('utf-8')).hexdigest()}"
    files = {definition_path.name if definition_path else "ability.yaml": digest}
    row = PackageVersion(
        source.package,
        identity.namespace,
        identity.name,
        source.version,
        "component",
        definition_path.parent if definition_path else None,
        "verified",
        definition=definition,
        files=files,
        digest=tree_digest(files),
    )
    return package, fingerprint, definitions, row


def package_principal(row: PackageVersion) -> str:
    """由受信安装目录派生本地宿主主体，不采纳包内自报的发布者。"""
    return f"local:package:{row.full_name}@{row.version}"


def prepare_local(
    catalog: AbilityCatalog,
    rows: Mapping[tuple[str, str], PackageVersion],
    offers: Mapping[str, HostOffer],
    dispatch: tuple[ToolRef, ...],
) -> dict[ToolRef, OperationContract]:
    """核对本地宿主与已捕获定义的对应关系，沿用授权目录原始摘要。"""
    pending = {}
    for principal, offer in offers.items():
        for ref in offer.refs:
            row = rows.get((ref.package, ref.version))
            if (
                row is None
                or row.problem
                or not row.digest
                or not row.definition
                or (ref.package, ref.version) != (row.full_name, row.version)
                or ref in pending
            ):
                raise CoreError("ACCESS_DENIED", "本地宿主必须引用已核定的唯一版本成员")
            if row.origin == "installed":
                if principal != package_principal(row) or row.lock_state != "ok" or ref in dispatch:
                    raise CoreError("ACCESS_DENIED", "安装版本与本地宿主身份不符")
            elif (
                row.origin != "builtin"
                or not principal.startswith("local:")
                or principal.startswith("local:package:")
            ):
                raise CoreError("ACCESS_DENIED", "内建宿主身份或来源无效")
            if catalog.version_digest(row.full_name, row.version) != row.digest:
                raise CoreError("ABILITY_VERSION_CONFLICT", "本地来源与目录不符")
            op = row.definition.operations.get(ref.member)
            if not op or not op.expose or not catalog.has_member(ref):
                raise CoreError("ACCESS_DENIED", "本地宿主成员未经核准")
            if op.mcp is not None:
                if (
                    row.origin != "installed"
                    or not op.mcp.read_only
                    or set(op.effects) - {"net:request"}
                ):
                    raise CoreError("ACCESS_DENIED", "MCP 只接受获准的只读快照")
            elif op.effects:
                raise CoreError("ACCESS_DENIED", "本地宿主成员未经核准")
            pending[ref] = OperationContract(
                principal,
                offer.contract,
                Draft202012Validator(op.output_schema, registry=Registry()),
                op.execution.timeout_ms / 1000,
                None,
                local=True,
                dispatch=ref in dispatch,
            )
    return pending
