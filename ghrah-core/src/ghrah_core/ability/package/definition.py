# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""读取并校验 v0.2 Ability 包定义。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import ManifestValidationError
from .member import AbilityType, Member
from .member_tables import _from_members
from .schema_fields import (
    _OPERATION_KEY_PATTERN,
    _RESOURCE_KEY_PATTERN,
    _SKILL_KEY_PATTERN,
    DEFINITION_FILE_NAME,
    SUPPORTED_SCHEMA_VERSIONS,
    V1_SEMVER_PATTERN,
)
from .yaml_input import load_yaml


def parse_definition(raw: str, *, source: str) -> AbilityDefinition:
    """读取 v1 两段式或 v2 成员列表的 YAML。"""
    data = load_yaml(raw)
    return definition_from_data(data, source=source)


def definition_from_data(data: Any, *, source: str) -> AbilityDefinition:
    """从已解析的映射构造定义（解析入口与生成器共用同一条校验路径）。

    Args:
        data: ``load_yaml`` 的结果（顶层应为映射）。
        source: 报错前缀。

    Returns:
        已校验的定义模型。

    Raises:
        ManifestValidationError: 顶层不是映射、格式版本不支持、契约不满足。
    """
    if not isinstance(data, dict):
        raise ManifestValidationError(f"{source}: {DEFINITION_FILE_NAME} 不是映射")
    data = _from_members(data, source)
    try:
        definition = AbilityDefinition.model_validate(data)
    except ValidationError as exc:
        raise ManifestValidationError(f"{source}: {exc}") from exc
    if definition.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ManifestValidationError(
            f"{source}: 不支持的 schema_version {definition.schema_version!r}，"
            f"只支持 {sorted(SUPPORTED_SCHEMA_VERSIONS)}"
        )
    if not V1_SEMVER_PATTERN.fullmatch(definition.identity.version):
        raise ManifestValidationError(
            f"{source}: v1 的 identity.version 必须是 SemVer core 三段"
            f"（MAJOR.MINOR.PATCH，每段 1-9 位十进制、无前导零、"
            f"不带预发布/构建元数据），当前是 {definition.identity.version!r}"
        )
    for key, operation in definition.operations.items():
        if operation.entry is not None and operation.entry.path != f"operations/{key}.py":
            raise ManifestValidationError(f"{source}.{key}: entry 必须是 operations/{key}.py")
    return definition


class AbilityIdentity(BaseModel):
    """容器身份：机器载体保留 namespace / name 两段，不反向拆字符串。

    ``namespace`` 即**包名**（包目录名）。``name`` 可省：用户级包（skill 池里的
    一个包就是一个能力）只有一层身份，此时 ``full_name`` 退化为 ``namespace``。
    """

    model_config = ConfigDict(extra="forbid")

    namespace: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")
    name: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]*$")
    version: str = Field(min_length=1)

    @property
    def full_name(self) -> str:
        """身份全名。

        用在拼成员全名、写 lock、比对是否同一个能力。

        Returns:
            ``namespace.name``；``name`` 缺席时退化为 ``namespace``。
        """
        return f"{self.namespace}.{self.name}" if self.name else self.namespace


class ExecutionSpec(BaseModel):
    """一次调用的执行约束。首版只支持 request 语义。"""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["request"]
    timeout_ms: int = Field(gt=0)
    cancellation: Literal["cooperative", "unsupported"]
    on_revoke: Literal["drain", "request_cancel"]
    retry: Literal["never"]


class McpMember(BaseModel):
    """固定服务器引用与远端原始工具名；不接受连接参数。"""

    model_config = ConfigDict(extra="forbid")
    server: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    read_only: bool = False
    """只读标注：只影响失败后的自动重放；缺省按可写处理。"""


class OperationDefinition(BaseModel):
    """一个可执行成员：参数、结果、副作用与执行约束。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    effects: list[str] = Field(default_factory=list)
    resources: dict[str, Any] = Field(default_factory=dict)
    execution: ExecutionSpec
    mcp: McpMember | None = Field(default=None, exclude_if=lambda value: value is None)
    entry: ContentResource | None = None
    """成员实现文件（v1 ``entry`` 的归一形状）：``operations/<键>.py``。

    v1 索引只写相对路径字符串；运行期需要包根 + 该路径来定位实现。外部包的
    Operation 由安装后的进程内 Provider 从版本根加载，内置包按目录约定 import。
    ``origin: mcp`` 的成员没有实现文件，此处为 ``None``。
    """

    tags: list[str] = Field(default_factory=list)
    """发现与过滤标签；v1 由实现模块的 ``TAGS`` 生成。"""

    permissions: dict[str, Any] = Field(default_factory=dict)
    """权限**申请值**（``PERMISSIONS``）；授权结果不在这里。"""

    expose: bool = True
    """是否进入模型工具面。

    ``True``（缺省）表示该成员按定义面投影成一个模型工具，工具名即成员键；
    ``False`` 表示只在内部可用（如 ``conversation``——它存在但没有工具绑定）。
    本字段是"是否进工具面"的**唯一权威**：实现脚本不再声明同名开关。
    """


class SkillBody(BaseModel):
    """技能正文的定位与媒体类型。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    media_type: str = Field(min_length=1)


class ContentResource(BaseModel):
    """Skill 内显式声明的静态文件；大小与摘要由生成器写入、捕获期核对。"""

    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1)
    media_type: str = Field(min_length=1)
    size: int | None = Field(default=None)
    """字节数（生成期写入）。"""

    digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    """内容摘要（生成期写入，``sha256:<hex>``）；捕获期据此核对文件字节。"""


class SkillDefinition(BaseModel):
    """一个技能成员：给模型看的说明 + 正文位置。

    一个能力包可以有 0 个、1 个或多个技能；每个技能独占一个目录
    （``skills/<name>/SKILL.md``），因此 ``body.path`` 总是带第二级目录。
    成员键 = 目录名 = ``SKILL.md`` frontmatter 的 ``name``。

    ``title`` / ``description`` 由正文 frontmatter 迁出；捕获期会以正文为准
    重新读出并覆盖。
    """

    model_config = ConfigDict(extra="forbid")

    title: str = ""
    description: str = ""
    body: SkillBody
    tags: list[str] = Field(default_factory=list)
    assets: dict[str, ContentResource] = Field(default_factory=dict)
    references: dict[str, ContentResource] = Field(default_factory=dict)
    scripts: dict[str, ContentResource] = Field(default_factory=dict)
    """技能委托执行的脚本（``scripts/`` 下的 ``.py``）；不是 operation，不生成 schema。"""


class AbilityDefinition(BaseModel):
    """一个 Ability 容器：身份 + 成员表。

    v1 头段不承载 ``provider_requirements`` 与顶层 ``assets``；Operation 成员的
    后端由包来源与 Provider 决定，资源归属各自 Skill。
    """

    model_config = ConfigDict(extra="forbid")

    format: Literal["ghrah.ability-definition"]
    schema_version: Literal["1", "2"]
    """wire 格式版本；解析期双读，生成器只写 ``"2"``。"""
    identity: AbilityIdentity
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    origin: Literal["source", "mcp"] = "source"
    """成员来源：``source``（包内脚本/技能）或 ``mcp``（由 ``tools/list`` 生成）。"""

    mcp: dict[str, Any] | None = None
    """``origin: mcp`` 时的连接声明（``{"server": <agentconf 名>}``），不含 URL/密钥。"""

    operations: dict[str, OperationDefinition] = Field(default_factory=dict)
    skills: dict[str, SkillDefinition] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_members(self) -> AbilityDefinition:
        """所有入口（包括持久恢复）都核对成员键、成员集与来源字段。"""
        for key in self.operations:
            if not _OPERATION_KEY_PATTERN.fullmatch(key):
                raise ValueError("非法成员键")
        for key in self.skills:
            if not _SKILL_KEY_PATTERN.fullmatch(key):
                raise ValueError("非法技能键")
        for skill in self.skills.values():
            for mapping in (skill.assets, skill.references, skill.scripts):
                if any(not _RESOURCE_KEY_PATTERN.fullmatch(key) for key in mapping):
                    raise ValueError("非法附件键")
        if not self.operations and not self.skills:
            raise ValueError("包必须至少有一个成员（Operation 或 Skill）")
        if self.origin == "mcp":
            if self.identity.namespace != "mcp":
                raise ValueError("origin: mcp 时 identity.namespace 必须是 mcp")
            server = (self.mcp or {}).get("server")
            if not isinstance(server, str) or not server:
                raise ValueError("origin: mcp 时必须声明 mcp.server")
            if set(self.mcp or {}) != {"server"}:
                raise ValueError("MCP 包只允许服务器引用")
            if not self.identity.name or not self.operations or self.skills:
                raise ValueError("MCP 包必须具名且仅含非空工具快照")
            for operation in self.operations.values():
                if (
                    operation.entry is not None
                    or operation.mcp is None
                    or operation.mcp.server != server
                ):
                    raise ValueError("MCP 成员必须绑定包服务器，且不得声明 entry")
        elif self.mcp is not None or any(o.mcp is not None for o in self.operations.values()):
            raise ValueError("origin: source 时不得声明 mcp")
        return self

    def to_members(self, *, ability_type: AbilityType = "external") -> list[Member]:
        """把成员表展开成统一的成员记录列表。

        每条记录的 ``data.path`` 是**相对 ability 根**的路径：``external`` 带
        ``<ns>/<name>/<version>/`` 前缀，``kernel`` 只带 ``<ns>/<name>/``（内置树
        没有版本层，解析时再去掉 namespace 段）。

        Args:
            ability_type: 所属包类型。

        Returns:
            按成员键升序的记录列表（operation / skill / mcp 混排）。

        Raises:
            ManifestValidationError: source 成员缺少 ``entry``。
        """
        namespace = self.identity.namespace
        name = self.identity.name or namespace
        package = namespace if name == namespace else f"{namespace}.{name}"
        version = None if ability_type == "kernel" else self.identity.version
        prefix = (
            f"{namespace}/{name}/" if ability_type == "kernel" else f"{namespace}/{name}/{version}/"
        )
        members: list[Member] = []
        for key in sorted(self.operations):
            operation = self.operations[key]
            data: dict[str, Any] = {
                "title": operation.title,
                "description": operation.description,
                "input_schema": dict(operation.input_schema),
                "output_schema": dict(operation.output_schema),
                "tags": list(operation.tags),
                "effects": list(operation.effects),
                "permissions": dict(operation.permissions),
                "resources": dict(operation.resources),
                "execution": operation.execution.model_dump(mode="json"),
                "expose": operation.expose,
            }
            if operation.mcp is not None:
                kind = "mcp"
                data["server"] = operation.mcp.server
                data["tool"] = operation.mcp.tool
                if operation.mcp.read_only:
                    data["read_only"] = True
            else:
                if operation.entry is None:
                    raise ManifestValidationError(
                        f"{self.container_name}: 成员 {key!r} 缺少 entry（source 包必须有实现文件）"
                    )
                kind = "operation"
                data["path"] = f"{prefix}{operation.entry.path}"
            members.append(
                Member(
                    namespace=namespace,
                    name=name,
                    member=f"{package}.{key}",
                    type=kind,  # type: ignore[arg-type]
                    version=version,
                    ability_type=ability_type,
                    data=data,
                )
            )
        for key in sorted(self.skills):
            skill = self.skills[key]
            members.append(
                Member(
                    namespace=namespace,
                    name=name,
                    member=f"{package}.{key}",
                    type="skill",
                    version=version,
                    ability_type=ability_type,
                    data={
                        "title": skill.title,
                        "description": skill.description,
                        "tags": list(skill.tags),
                        "path": f"{prefix}{skill.body.path}",
                        "media_type": skill.body.media_type,
                        "assets": {
                            name_: resource.model_dump(mode="json", exclude_none=True)
                            for name_, resource in skill.assets.items()
                        },
                        "references": {
                            name_: resource.model_dump(mode="json", exclude_none=True)
                            for name_, resource in skill.references.items()
                        },
                        "scripts": {
                            name_: resource.model_dump(mode="json", exclude_none=True)
                            for name_, resource in skill.scripts.items()
                        },
                    },
                )
            )
        return members

    @property
    def container_name(self) -> str:
        """容器名（= 目录名 = 局部别名候选）。

        用在扫描期与目录名做一致性校验、以及局部别名展示。

        Returns:
            ``identity.name``；缺席时取 ``namespace``。
        """
        return self.identity.name or self.identity.namespace
