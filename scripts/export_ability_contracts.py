# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""从 Python 作者模型单向生成 Ability 消费者的 Zod 校验器。

生成物共享同一个受限 schema 子集：
- ``ability-tree.generated.ts``：既有 Scheme 能力树契约；
- ``ability-control.generated.ts``：观察端能力管理面契约；
- ``agent-control.generated.ts``：观察端 Agent 资源契约；
- ``agentconf-control.generated.ts``：观察端 Agentconf 连接配置契约；
- ``hitl.generated.ts``：命令审批记忆候选契约。
- ``permission-control.generated.ts``：Agent 配置资源与权限审查契约。
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ghrah.ability.content import ContentDescription, ContentReadRequest, ContentReadResult
from ghrah.protocol.ability_control import (
    AbilityAdminView,
    AbilityApiErrorResponse,
    AbilityApiErrorView,
    AbilityApiFeatures,
    AbilityApiStatus,
    AbilityBoundToolView,
    AbilityChangesPage,
    AbilityChangeView,
    AbilityContentResourceView,
    AbilityExecutionView,
    AbilityGrantPolicyView,
    AbilityGrantView,
    AbilityInstancesView,
    AbilityInstanceVersionView,
    AbilityInstanceView,
    AbilityLifecycleView,
    AbilityMcpAbilityInput,
    AbilityMcpAgentconfView,
    AbilityMcpConnectionInput,
    AbilityMcpDraftAuth,
    AbilityMcpDraftProbeRequest,
    AbilityMcpDraftProbeView,
    AbilityMcpInstallMemberView,
    AbilityMcpInstallRequest,
    AbilityMcpInstallView,
    AbilityMcpMemberView,
    AbilityMcpProbeErrorView,
    AbilityMcpProbeRequest,
    AbilityMcpProbeView,
    AbilityMcpResourceView,
    AbilityMcpServerInfoView,
    AbilityMcpServerInput,
    AbilityMcpSnapshotView,
    AbilityMcpToolView,
    AbilityNamedResourceView,
    AbilityOperationMemberView,
    AbilityPackageCatalogView,
    AbilityPackageDetailView,
    AbilityPackageGroupAgentView,
    AbilityPackageGroupProjectView,
    AbilityPackageGroupsView,
    AbilityPackageGroupVersionView,
    AbilityPackageGroupView,
    AbilityPackageImportView,
    AbilityPackageVersionDetail,
    AbilityPackageVersionProfileView,
    AbilityPackageVersionRow,
    AbilityPendingRespawnView,
    AbilitySkillMemberView,
    AbilitySurfaceEntryView,
    AbilitySurfaceView,
    AbilityTreeChangeResult,
    AbilityUnboundVersionView,
    AbilityVerifyView,
)
from ghrah.protocol.ability_tree import (
    AbilityTreeView,
    BindToolRequest,
    GrantAbilityRequest,
    RevokeAbilityRequest,
    TreeChangeResult,
    UnbindToolRequest,
)
from ghrah.protocol.agent_control import (
    AgentAbilitySummary,
    AgentAdminView,
    AgentConfigResourcePatch,
    AgentConfigResourceUpdateView,
    AgentConfigResourceView,
    AgentCreateRequest,
    AgentDeletedView,
    AgentDesiredStateRequest,
    AgentListView,
    AgentOriginView,
    AgentPresentationView,
    AgentPromptSummary,
    AgentRuntimeView,
    AgentSpecificationSummary,
    AgentSpecPatch,
    AgentSummaryView,
    AgentTemplateArchiveRequest,
    AgentTemplateContextOverridesView,
    AgentTemplateContextPolicyView,
    AgentTemplateCreateRequest,
    AgentTemplateDetailView,
    AgentTemplateListView,
    AgentTemplateMemberView,
    AgentTemplateMetadataView,
    AgentTemplateModelView,
    AgentTemplatePathRequestView,
    AgentTemplatePermissionRequestView,
    AgentTemplatePersistenceView,
    AgentTemplatePromptView,
    AgentTemplateReferencesView,
    AgentTemplateReferenceView,
    AgentTemplateRevisionSummaryView,
    AgentTemplateRevisionsView,
    AgentTemplateSummaryView,
    AgentTemplateSurfaceView,
    AgentTemplateUnarchiveRequest,
    AgentTemplateUpdateRequest,
)
from ghrah.protocol.agentconf_control import (
    AgentconfCapabilityConflictView,
    AgentconfCapabilityDetailView,
    AgentconfCapabilityListView,
    AgentconfCapabilitySummary,
    AgentconfCapabilityUpdatePreviewView,
    AgentconfCapabilityUpdateRequest,
    AgentconfCapabilityUpdateResultView,
    AgentconfDeletedView,
    AgentconfEndpointCreateRequest,
    AgentconfEndpointListView,
    AgentconfEndpointPatchRequest,
    AgentconfEndpointResolveView,
    AgentconfEndpointView,
    AgentconfMcpProviderCreateRequest,
    AgentconfMcpProviderListView,
    AgentconfMcpProviderPatchRequest,
    AgentconfMcpProviderReferencesView,
    AgentconfMcpProviderView,
    AgentconfMcpServerCreateRequest,
    AgentconfMcpServerListView,
    AgentconfMcpServerPatchRequest,
    AgentconfMcpServerResolveView,
    AgentconfMcpServerView,
    AgentconfProviderCreateRequest,
    AgentconfProviderListView,
    AgentconfProviderPatchRequest,
    AgentconfProviderReferencesView,
    AgentconfProviderView,
    AgentconfRevisionRequest,
    AgentconfStatusView,
    BindingView,
    McpProviderReferenceView,
)
from ghrah.protocol.payloads.agent import ShellRememberOptions
from ghrah.protocol.permission_control import (
    PermissionEffectiveView,
    PermissionExplainRequest,
    PermissionExplainView,
    PermissionPolicy,
    PermissionPolicyView,
    PermissionPresetsView,
)
from ghrah.protocol.views.core import AgentConfigPatch, AgentConfigUpdateView, AgentConfigView
from pydantic import BaseModel

TREE_MODELS = (
    AbilityTreeView,
    GrantAbilityRequest,
    RevokeAbilityRequest,
    BindToolRequest,
    UnbindToolRequest,
    TreeChangeResult,
    ContentReadRequest,
    ContentDescription,
    ContentReadResult,
)

CONTROL_MODELS = (
    AbilityApiStatus,
    AbilityApiFeatures,
    AbilityGrantView,
    AbilityBoundToolView,
    AbilitySurfaceEntryView,
    AbilityPendingRespawnView,
    AbilityLifecycleView,
    AbilityGrantPolicyView,
    AbilitySurfaceView,
    AbilityAdminView,
    AbilityChangeView,
    AbilityChangesPage,
    AbilityTreeChangeResult,
    AbilityApiErrorView,
    AbilityApiErrorResponse,
    AbilityPackageVersionRow,
    AbilityPackageCatalogView,
    AbilityPackageGroupAgentView,
    AbilityPackageGroupProjectView,
    AbilityPackageGroupVersionView,
    AbilityPackageGroupView,
    AbilityPackageGroupsView,
    AbilityPackageImportView,
    AbilityVerifyView,
    AbilityPackageVersionDetail,
    AbilityPackageDetailView,
    AbilityContentResourceView,
    AbilityNamedResourceView,
    AbilityExecutionView,
    AbilityMcpMemberView,
    AbilityOperationMemberView,
    AbilitySkillMemberView,
    AbilityMcpSnapshotView,
    AbilityPackageVersionProfileView,
    AbilityMcpProbeRequest,
    AbilityMcpServerInfoView,
    AbilityMcpToolView,
    AbilityMcpResourceView,
    AbilityMcpProbeErrorView,
    AbilityMcpProbeView,
    AbilityMcpDraftAuth,
    AbilityMcpDraftProbeRequest,
    AbilityMcpDraftProbeView,
    AbilityMcpConnectionInput,
    AbilityMcpServerInput,
    AbilityMcpAbilityInput,
    AbilityMcpInstallRequest,
    AbilityMcpInstallMemberView,
    AbilityMcpInstallView,
    AbilityMcpAgentconfView,
    AbilityInstanceVersionView,
    AbilityInstanceView,
    AbilityUnboundVersionView,
    AbilityInstancesView,
)

AGENT_MODELS = (
    AgentPromptSummary,
    AgentRuntimeView,
    AgentAbilitySummary,
    AgentPresentationView,
    AgentOriginView,
    AgentSpecificationSummary,
    AgentSummaryView,
    AgentListView,
    AgentAdminView,
    AgentCreateRequest,
    AgentSpecPatch,
    AgentDesiredStateRequest,
    AgentDeletedView,
    # agent-templates：按依赖顺序登记，生成物同 target（不新增生成 target）。
    AgentTemplateMetadataView,
    AgentTemplateMemberView,
    AgentTemplateModelView,
    AgentTemplatePromptView,
    AgentTemplatePersistenceView,
    AgentTemplateContextOverridesView,
    AgentTemplateContextPolicyView,
    AgentTemplateSurfaceView,
    AgentTemplatePermissionRequestView,
    AgentTemplatePathRequestView,
    AgentTemplateSummaryView,
    AgentTemplateListView,
    AgentTemplateDetailView,
    AgentTemplateRevisionSummaryView,
    AgentTemplateRevisionsView,
    AgentTemplateReferenceView,
    AgentTemplateReferencesView,
    AgentTemplateCreateRequest,
    AgentTemplateUpdateRequest,
    AgentTemplateArchiveRequest,
    AgentTemplateUnarchiveRequest,
)

TREE_TARGET = "ghrah-observer-webui/packages/protocol/src/ability-tree.generated.ts"
CONTROL_TARGET = "ghrah-observer-webui/packages/protocol/src/ability-control.generated.ts"
AGENT_TARGET = "ghrah-observer-webui/packages/protocol/src/agent-control.generated.ts"
AGENTCONF_TARGET = "ghrah-observer-webui/packages/protocol/src/agentconf-control.generated.ts"

AGENTCONF_MODELS = (
    AgentconfStatusView,
    AgentconfRevisionRequest,
    AgentconfDeletedView,
    BindingView,
    AgentconfProviderView,
    AgentconfProviderListView,
    AgentconfProviderCreateRequest,
    AgentconfProviderPatchRequest,
    AgentconfProviderReferencesView,
    AgentconfEndpointView,
    AgentconfEndpointListView,
    AgentconfEndpointCreateRequest,
    AgentconfEndpointPatchRequest,
    AgentconfEndpointResolveView,
    AgentconfMcpProviderView,
    AgentconfMcpProviderListView,
    AgentconfMcpProviderCreateRequest,
    AgentconfMcpProviderPatchRequest,
    McpProviderReferenceView,
    AgentconfMcpProviderReferencesView,
    AgentconfMcpServerView,
    AgentconfMcpServerListView,
    AgentconfMcpServerCreateRequest,
    AgentconfMcpServerPatchRequest,
    AgentconfMcpServerResolveView,
    AgentconfCapabilityConflictView,
    AgentconfCapabilityDetailView,
    AgentconfCapabilityListView,
    AgentconfCapabilitySummary,
    AgentconfCapabilityUpdatePreviewView,
    AgentconfCapabilityUpdateRequest,
    AgentconfCapabilityUpdateResultView,
)


def _schema_expression(
    schema: dict[str, Any],
    emit: Callable[[str], None],
    external: frozenset[str],
    imported: set[str],
) -> str:
    """把受限 JSON Schema 片段翻译成 zod 表达式；未知规则直接失败。"""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        if name in external:
            imported.add(name)
            return name + "Schema"
        emit(name)
        return name + "Schema"
    if "const" in schema:
        return f"z.literal({json.dumps(schema['const'], ensure_ascii=False)})"
    if "enum" in schema:
        return f"z.enum({json.dumps(schema['enum'], ensure_ascii=False)})"
    if "anyOf" in schema:
        items = ",".join(
            _schema_expression(item, emit, external, imported) for item in schema["anyOf"]
        )
        return "z.union([" + items + "])"
    kind = schema.get("type")
    if kind == "object":
        if "properties" not in schema:
            return "z.record(z.unknown())"
        fields = []
        for key, item in schema["properties"].items():
            value = _schema_expression(item, emit, external, imported)
            if key not in schema.get("required", []):
                if item.get("x-omit-default"):
                    value += ".optional()"
                elif "default" in item:
                    value += f".default({json.dumps(item['default'], ensure_ascii=False)})"
                elif item.get("type") == "array":
                    value += ".default([])"
            fields.append(f"{json.dumps(key)}:{value}")
        return "z.object({" + ",".join(fields) + "}).strict()"
    if kind == "array":
        if "prefixItems" in schema:
            # 定长元组（如 safe_extra_sub_commands 的 [命令, [子命令...]]）。
            parts = ",".join(
                _schema_expression(item, emit, external, imported) for item in schema["prefixItems"]
            )
            return "z.tuple([" + parts + "])"
        value = "z.array(" + _schema_expression(schema["items"], emit, external, imported) + ")"
        for rule, method in (("minItems", "min"), ("maxItems", "max")):
            if rule in schema:
                value += f".{method}({schema[rule]})"
        return value
    if kind == "null":
        return "z.null()"
    if kind == "boolean":
        return "z.boolean()"
    if kind == "string":
        value = "z.string()"
        if schema.get("format") == "date-time":
            value += ".datetime()"
        if "pattern" in schema:
            value += ".regex(new RegExp(" + json.dumps(schema["pattern"]) + "))"
        return value
    if kind in {"integer", "number"}:
        value = "z.number()" + (".int()" if kind == "integer" else "")
        for rule, method in (("minimum", "min"), ("maximum", "max")):
            if rule in schema:
                value += f".{method}({schema[rule]})"
        return value
    raise ValueError(f"未支持的 schema: {schema}")


def _generate(
    models: tuple[type[BaseModel], ...],
    *,
    external: frozenset[str] = frozenset(),
    external_source: str = "./ability-tree.generated.js",
    preamble: tuple[str, ...] = (),
) -> str:
    """生成一组模型对应的 zod 校验器；同一 schema 子集，未知规则拒绝生成。"""
    definitions: dict[str, Any] = {}
    for model in models:
        schema = model.model_json_schema()
        definitions.update(schema.pop("$defs", {}))
        definitions[model.__name__] = schema
    lines = [
        # 生成物头部的 SPDX 标签以字面量形式出现在本文件里；用 REUSE ignore 块
        # 阻止 reuse lint 把它误读成本文件自身的许可声明。
        # REUSE-IgnoreStart
        "// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>",
        "//",
        "// SPDX-License-Identifier: Apache-2.0",
        # REUSE-IgnoreEnd
        "",
        "/** Generated by scripts/export_ability_contracts.py; edit the Python author. */",
        'import { z } from "zod";',
        *preamble,
    ]
    preamble_end = len(lines)
    imported: set[str] = set()
    emitted: set[str] = set()

    def emit(name: str) -> None:
        if name in emitted:
            return
        value = _schema_expression(definitions[name], emit, external, imported)
        if name == "AbilityNode":
            value += ".refine(v=>new Set(v.operations.map(x=>x.key)).size===v.operations.length)"
        if name == "AbilityTreeView":
            for field, key in (("abilities", "alias"), ("bound_tools", "name")):
                value += f".refine(v=>new Set(v.{field}.map(x=>x.{key})).size===v.{field}.length)"
        if name == "TreeChangeResult":
            value += ".refine(v=>(v.view===null)!==(v.error===null))"
        if name == "AbilityMcpProbeView":
            value += ".refine(v=>(v.error===null)===v.ok)"
        if name == "AbilityMcpDraftProbeView":
            value += ".refine(v=>(v.error===null)===v.ok)"
        if name == "AbilityMcpDraftAuth":
            value += '.refine(v=>(v.mode==="header")===(v.header!==null))'
        if name == "AbilityMcpInstallRequest":
            value += ".refine(v=>new Set(v.tools).size===v.tools.length)"
        # 模板契约的跨字段约束：JSON Schema 表达不了，按既有惯例手工补 refine，
        # 保证 TS 侧与 Python `model_validator` 拒绝同一批请求。
        if name == "AgentTemplatePackageView":
            value += ".refine(v=>!(v.whole_container&&(v.operations.length>0||v.skills.length>0)))"
        if name == "AgentTemplateOperationView":
            value += ".refine(v=>v.visible||!v.available)"
        if name == "AgentTemplatePathRequestView":
            value += '.refine(v=>(v.scope==="package")===(v.package!==null))'
        if name == "PermissionMatch":
            value += (
                ".refine(v=>v.member!==null||v.path_prefix!==null||v.command_prefix!==null)"
                ".refine(v=>v.path_prefix===null||"
                "(v.path_prefix.trim()!==''&&!v.path_prefix.startsWith('/')"
                "&&!/^[A-Za-z]:/.test(v.path_prefix)"
                "&&!v.path_prefix.includes('\\\\')&&!v.path_prefix.includes('\\0')"
                "&&!v.path_prefix.split('/').includes('..')))"
            )
        if name == "PermissionPolicy":
            value += ".refine(v=>new Set(v.rules.map(x=>x.id)).size===v.rules.length)"
        if name == "AgentModelPatchFields":
            value += (
                ".refine(v=>v.endpoint_name!==null&&"
                "(v.endpoint_name!==undefined||v.model_overrides!==undefined))"
            )
        lines.append(f"export const {name}Schema = {value};")
        lines.append(f"export type {name} = z.infer<typeof {name}Schema>;")
        emitted.add(name)

    for model in models:
        emit(model.__name__)
    if imported:
        names = ", ".join(f"{name}Schema" for name in sorted(imported))
        lines.insert(preamble_end, f'import {{ {names} }} from "{external_source}";')
    return "\n".join(lines) + "\n"


PERMISSION_MODELS = (
    PermissionPolicy,
    PermissionPolicyView,
    PermissionEffectiveView,
    PermissionExplainRequest,
    PermissionExplainView,
    PermissionPresetsView,
    AgentConfigView,
    AgentConfigResourceView,
    AgentConfigResourcePatch,
    AgentConfigResourceUpdateView,
    AgentConfigPatch,
    AgentConfigUpdateView,
)


def _targets() -> list[tuple[Path, str]]:
    """返回生成物的目标路径与预期内容。"""
    root = Path(__file__).resolve().parents[1]
    tree_text = _generate(
        TREE_MODELS,
        preamble=(
            "export const AbilityTreeIdSchema = z.string().regex("
            "/^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/);",
        ),
    )
    exported = frozenset(re.findall(r"export const (\w+)Schema", tree_text))
    control_text = _generate(CONTROL_MODELS, external=exported)
    agent_text = _generate(AGENT_MODELS)
    agentconf_text = _generate(AGENTCONF_MODELS)
    return [
        (root / TREE_TARGET, tree_text),
        (root / CONTROL_TARGET, control_text),
        (root / AGENT_TARGET, agent_text),
        (root / AGENTCONF_TARGET, agentconf_text),
        (
            root / "ghrah-observer-webui/packages/protocol/src/permission-control.generated.ts",
            _generate(
                PERMISSION_MODELS,
                external=frozenset({"AgentSpecificationSummary"}),
                external_source="./agent-control.generated.js",
            ),
        ),
        (
            root / "ghrah-observer-webui/packages/protocol/src/hitl.generated.ts",
            _generate((ShellRememberOptions,)),
        ),
    ]


def main() -> None:
    """生成或者核对字段和约束的单向产物。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale: list[str] = []
    for target, text in _targets():
        current = target.read_text() if target.exists() else ""
        if current == text:
            continue
        if args.check:
            stale.append(str(target))
            continue
        target.write_text(text)
    if stale:
        raise SystemExit("Ability contracts are stale: " + ", ".join(stale))


if __name__ == "__main__":
    main()
