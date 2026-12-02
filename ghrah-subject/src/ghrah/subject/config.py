# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Subject 配置定义。

管理 Subject 的运行时配置，包括工作区路径、数据库路径、权限策略和 Core 连接。

配置拆分：把上帝配置对象拆为各 Unit 独立配置切片，`from_env()` 向后兼容。
旧 flat 字段（workspace_root/db_path/manifest_root/hitl_policy/core/log_level）保留为兼容真相，
新 slice（persistence/sandbox/manifest/hitl）由 flat 字段派生或可显式传入。
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import InitVar, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from ghrah.protocol.types import RecoveryAction

if TYPE_CHECKING:
    from ghrah.ability.access.policy import GrantPolicy

logger = logging.getLogger(__name__)


def _split_tokens(value: str) -> list[str]:
    """按逗号/分号/空白切分并去空（safe 命令扩展白名单解析）。"""
    tokens = value.replace(";", ",").replace("\t", ",").replace(" ", ",").split(",")
    return [tok for tok in tokens if tok]


def _parse_sub_commands(value: str) -> dict[str, list[str]]:
    """解析 ``base:sub1,sub2;base2:sub3`` 形状的子命令扩展白名单。

    冒号前为基础命令，逗号分隔子命令；分号（或空白）分隔多组
    （组内逗号是子命令分隔符，不在组间切割）。
    """
    result: dict[str, list[str]] = {}
    for group in [g for g in value.replace("\t", ";").replace(" ", ";").split(";") if g]:
        if ":" not in group:
            continue
        base, _, subs = group.partition(":")
        base = base.strip().lower()
        if base and subs:
            result.setdefault(base, []).extend(
                s.strip().lower() for s in subs.split(",") if s.strip()
            )
    return result


def _safe_float(value: str, default: float, name: str) -> float:
    try:
        return float(value)
    except ValueError, TypeError:
        logger.warning("Invalid float for %s=%r, using default %s", name, value, default)
        return default


def _safe_int(value: str | None, default: int | None, name: str) -> int | None:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError, TypeError:
        logger.warning("Invalid int for %s=%r, using default %s", name, value, default)
        return default


@dataclass
class HITLPolicyConfig:
    """HITL 权限策略配置。

    运行时覆盖层，用于收紧 manifest 声明的权限：
    - auto_approve_abilities：管理员强制放行的能力（覆盖 manifest 的 require_hitl=True）
    - require_approval_by_default：对未在 manifest 中注册的能力的兜底策略
    - allowed_paths：允许访问的路径白名单（用于文件系统权限检查）
    - workspace_root：工作区根路径，此路径下的操作自动放行
    - safe_extra_commands：部署方追加的基础命令 safe 白名单（如 pnpm、make）
    - safe_extra_sub_commands：部署方追加的子命令 safe 白名单
      （{"pnpm": ("test", "type-check")} 形状；只增不减，保持 fail-closed）
    - wait_timeout：审批等待秒数，默认 -1 表示无限等待
    - hitl_consecutive_timeout_limit / hitl_degraded_timeout：兼容旧配置，当前运行时已停用
    - environment_injection：环境信息注入开关——True 时 CoreUnit spawn
      流程组装环境快照注入 [Environment] prompt 段。默认 False（零隐式）

    注意：能力的 require_hitl/fs_write/fs_read_only/shell_access 标记
    从 manifest PermissionFlags 中获取，不再在此配置中指定。
    """

    auto_approve_abilities: list[str] = field(default_factory=list)
    require_approval_by_default: bool = True
    allowed_paths: list[str] = field(default_factory=list)
    workspace_root: str | None = None
    safe_extra_commands: list[str] = field(default_factory=list)
    safe_extra_sub_commands: dict[str, list[str]] = field(default_factory=dict)
    hitl_consecutive_timeout_limit: int = 0
    hitl_degraded_timeout: float = 30.0
    environment_injection: bool = False
    wait_timeout: float = -1.0


@dataclass
class CoreTransportConfig:
    """Core 传输层配置（原 CoreConnectionConfig，语义更准：传输层）。

    Subject 通过 WebSocket 连接 Core，接收命令并推送事件。

    Attributes:
        url: Core WebSocket URL，如 "ws://localhost:4111/ws"
        reconnect_interval: 重连间隔（秒）
        max_reconnect_attempts: 最大重连尝试次数，None 表示无限重试
        ping_interval: 心跳间隔（秒）
        command_timeout: 命令执行超时时间（秒）
        cluster_id: Subject 持有的稳定 cluster 标识（MVP 单元素，默认 "default"），
            连接/重连成功后自动发 init_cluster(cluster_id)；不复用 transport 随机 client_id
    """

    url: str = "ws://localhost:4111/ws"
    reconnect_interval: float = 5.0
    max_reconnect_attempts: int | None = None
    ping_interval: float = 30.0
    command_timeout: float = 300.0
    cluster_id: str = "default"


@dataclass
class PersistenceConfig:
    """持久化 Unit 配置切片。

    Attributes:
        db_path: SQLite 数据库文件路径（持久化 ActionChain 和上下文）
    """

    db_path: str = os.path.expanduser("~/.ghrah/subject.db")


@dataclass
class SandboxUnitConfig:
    """sandbox Unit 配置切片。

    注意：区别于 ``SandboxExecutorConfig``（executor 内部：max_output_bytes/blocked_commands
    /env_overrides）。本切片用于 Subject 的执行服务装配。

    Attributes:
        workspace_root: 工作区根路径（Subject 持有的文件系统根目录）
        default_timeout: 默认命令超时（秒），现从 core.command_timeout 拆出独立字段
        shell_backend: 完整 Subject 的 Shell 执行后端
        shell_runtime_roots: 部署方显式配置的只读 Linux 工具链目录
    """

    workspace_root: str = os.path.expanduser("~/ghrah-workspace")
    default_timeout: float = 300.0

    shell_backend: Literal["native", "bubblewrap"] = "native"
    shell_runtime_roots: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.shell_backend not in ("native", "bubblewrap"):
            raise ValueError("sandbox.shell_backend 必须为 native 或 bubblewrap")
        if not isinstance(self.shell_runtime_roots, (tuple, list)) or any(
            not isinstance(root, str) or not Path(root).is_absolute()
            for root in self.shell_runtime_roots
        ):
            raise ValueError("sandbox.shell_runtime_roots 必须是绝对路径列表")
        self.shell_runtime_roots = tuple(self.shell_runtime_roots)


@dataclass
class ManifestConfig:
    """manifest Unit 配置切片。

    Attributes:
        manifest_root: manifest 存储根路径
    """

    manifest_root: str = os.path.expanduser("~/.ghrah/manifests")


@dataclass
class AbilityConfig:
    """本地能力来源、部署文件根和权限判定档位。"""

    install_root: str | None = None
    filesystem_roots: tuple[str, ...] = ()
    permission_authority: Literal["legacy", "shadow", "v2"] = "legacy"

    def __post_init__(self) -> None:
        if self.permission_authority not in ("legacy", "shadow", "v2"):
            raise ValueError("ability.permission_authority 必须是 legacy、shadow 或 v2")
        if self.install_root is not None and not Path(self.install_root).is_absolute():
            raise ValueError("ability.install_root 必须是绝对路径")
        if not isinstance(self.filesystem_roots, (tuple, list)) or any(
            not isinstance(root, str) or not Path(root).is_absolute()
            for root in self.filesystem_roots
        ):
            raise ValueError("ability.filesystem_roots 必须是绝对路径列表")
        self.filesystem_roots = tuple(
            sorted({str(Path(p).resolve()) for p in self.filesystem_roots})
        )


# transport kind 配置（当前仅实现 websocket，预留 ipc/grpc）
@dataclass
class TransportKindConfig:
    """transport kind 配置（当前仅实现 websocket，预留 ipc/grpc/http）。

    Attributes:
        core: core 传输层类型，websocket | ipc | grpc
        observer: observer 传输层类型，websocket | ipc | http | grpc
    """

    core: str = "websocket"
    observer: str = "websocket"


@dataclass
class ProjectConfig:
    """project Unit 配置切片。

    Attributes:
        bootstrap_workspace_locator: default project 首启 bootstrap 用的工作区
            locator（git 类型，``file://`` 解析）。空串表示派生自
            ``sandbox.workspace_root + "/projects/default"``（由
            ``SubjectConfig.__post_init__`` 填充）。
        default_root_locator_template: 新 Project Root 模板，``{project_id}``
            占位符由 ProjectManager 替换。
    """

    bootstrap_workspace_locator: str = ""
    default_root_locator_template: str = "~/.ghrah/projects/{project_id}"


@dataclass
class RecoveryConfig:
    """recovery Unit 配置切片。

    Attributes:
        enabled: 是否在 engine.start() 末尾触发 reconcile
        subject_id: 对账归属的 subject 标识（默认 "default"）
        on_unknown_workspace: reconcile 遇到孤立 workspace 时的默认策略
        reconcile_on_start: 启动时是否自动对账（enabled 之外的独立开关）
        bootstrap_default_project: 首启自动建 default project
    """

    enabled: bool = True
    subject_id: str = "default"
    on_unknown_workspace: RecoveryAction = RecoveryAction.PAUSE
    reconcile_on_start: bool = True
    bootstrap_default_project: bool = True


@dataclass
class RoomFilterConfig:
    """Room Filter Unit 配置切片（能力结果 → RoomLog 显式 Filter）。

    白名单配置驱动（零隐式行为——非白名单/无 room 上下文的
    能力结果一律不落 Room；manifest ``chat_visible`` 元数据扩展留待后续）。

    默认白名单 = ``conversation`` + ``end_task``：两者都是"对用户可见的
    回合结果"（会话回复 / 任务终止时的最终答复），Room 页需要全部渲染。

    Attributes:
        enabled: 是否挂载 Filter Unit（False = 完全无过滤行为）
        abilities: 白名单能力名（命中且 success 且带 room 上下文才落账）
    """

    enabled: bool = True
    abilities: tuple[str, ...] = ("conversation", "end_task")


@dataclass
class MediaConfig:
    """项目级附件（媒体）配置切片。

    附件是 Project Root 下的内容寻址资源，经观测端 HTTP API
    ``/api/v1/projects/{project_id}/attachments`` 上传/读取。本切片只控制
    Subject 侧的存储与读取策略；上传格式白名单是「部署方显式声明」的，
    不做隐式放行。

    Attributes:
        enabled: 是否开放附件端点（False 时端点返回 503 ``media_disabled``；
            env GHRAH_SUBJECT_MEDIA_ENABLED）
        max_upload_bytes: 单文件上传上限（字节，默认 64 MiB；``<= 0`` 表示
            不限制；env GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES）
        allowed_mime_prefixes: 允许上传的 MIME 前缀（逗号分隔；空元组表示
            不限制；env GHRAH_SUBJECT_MEDIA_ALLOWED_MIME_PREFIXES）
        range_requests: 是否支持 ``Range`` 分段读取（False 时忽略 Range、
            始终返回完整字节；env GHRAH_SUBJECT_MEDIA_RANGE_REQUESTS）
    """

    enabled: bool = True
    max_upload_bytes: int = 64 * 1024 * 1024
    allowed_mime_prefixes: tuple[str, ...] = (
        "image/",
        "audio/",
        "video/",
        "text/",
        "application/",
    )
    range_requests: bool = True


@dataclass
class PluginTrustConfig:
    """插件信任边界切片（双层权威的 Subject 层）。

    信任闸：entry_points 可被加载的 plugin_id 白名单（发现 ≠ 启用 ≠ 信任）。
    供 ``subject plugin verify`` 默认模式与装配链挂载期强制执行。

    Attributes:
        discoverable: 信任清单（plugin_id；env GHRAH_SUBJECT_PLUGIN_TRUST 逗号分隔）
    """

    discoverable: list[str] = field(default_factory=list)

    @property
    def trust_set(self) -> frozenset[str]:
        """信任集合（去重、保序无关）。"""

        return frozenset(self.discoverable)


@dataclass
class TaskStoreConfig:
    """任务归因内核切片（TaskStoreUnit 配置；**可选组件**，非系统必要组件）。

    目标装配形态是插件（经 ``ghrah.plugins`` 发现 + 信任闸 + Project 装配
    清单挂载）；当前经 builtin 链挂载属待纠正偏离。

    Attributes:
        enabled: 是否挂载 TaskStoreUnit（False 时归因命令回落 Unknown command；
            env GHRAH_SUBJECT_TASKSTORE_ENABLED）
        db_path: 内核三表 sqlite 路径（env GHRAH_SUBJECT_TASKSTORE_DB）
    """

    enabled: bool = True
    db_path: str = os.path.expanduser("~/.ghrah/taskstore.sqlite3")


def _env_positive_int(name: str, default: int) -> int:
    """读一个正整数环境变量；缺失或非法时回落到默认值。

    Args:
        name: 环境变量名
        default: 默认值（必须为正）

    Returns:
        正整数
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value > 0 else default


@dataclass
class SubjectConfig:
    """Subject 运行时配置（各 Unit 配置切片的容器）。

    Subject 是系统的控制面/执行层，持有工作区、执行沙箱命令、
    持久化 ActionChain、裁决 HITL、组装跨 Agent 上下文。

    向后兼容：旧 flat 字段（workspace_root/db_path/manifest_root/hitl_policy/core/log_level）
    仍可被 SubjectConfig(workspace_root=...) 构造。Unit 经 ``config.<slice>`` 读自己那一片；
    ``__post_init__`` 负责在 slice 未显式传入时由 flat 字段派生。

    Slice 字段（persistence/sandbox/manifest/hitl）通过 InitVar 传入，
    读期以只读 property 暴露为非 Optional 类型（mypy strict 友好）。

    Attributes:
        workspace_root: 工作区根路径（Subject 持有的文件系统根目录）
        db_path: SQLite 数据库文件路径（持久化 ActionChain 和上下文）
        manifest_root: manifest 存储根路径
        hitl_policy: HITL 权限策略配置
        core: Core 传输层配置
        log_level: 日志级别（根 logger）
        log_levels: 定向日志级别（形如 ``ghrah=DEBUG,aiosqlite=WARNING``；只改指定
            logger，根级别不受影响——用于在端侧观察执行轨迹而不被第三方库洪泛）
        log_file: 日志文件路径（空 = 只写终端；非空 = 终端与文件双写）
        transport: transport kind 配置（websocket/ipc/grpc）
        enabled_third_party_units: 第三方 Unit allowlist
        ability_grant_policy: 启动期 Ability 授权策略；None 表示不授予任何能力，
            策略只在 spawn 时物化进关系库，运行期读取不重算
    """

    # 旧 flat 字段保留，避免破坏 scripts/start_all.py / conftest.py / 外部构造代码。
    workspace_root: str = os.path.expanduser("~/ghrah-workspace")
    db_path: str = os.path.expanduser("~/.ghrah/subject.db")
    manifest_root: str = os.path.expanduser("~/.ghrah/manifests")
    hitl_policy: HITLPolicyConfig = field(default_factory=HITLPolicyConfig)
    core: CoreTransportConfig = field(default_factory=CoreTransportConfig)
    log_level: str = "INFO"
    log_levels: str = ""
    log_file: str = ""

    # slice 显式传入入口（InitVar：不成为实例字段，仅参与 __post_init__）。
    persistence_slice: InitVar[PersistenceConfig | None] = None
    sandbox_slice: InitVar[SandboxUnitConfig | None] = None
    manifest_slice: InitVar[ManifestConfig | None] = None
    hitl_slice: InitVar[HITLPolicyConfig | None] = None
    project_slice: InitVar[ProjectConfig | None] = None
    recovery_slice: InitVar[RecoveryConfig | None] = None
    room_filter_slice: InitVar[RoomFilterConfig | None] = None
    plugin_trust_slice: InitVar[PluginTrustConfig | None] = None
    taskstore_slice: InitVar[TaskStoreConfig | None] = None
    media_slice: InitVar[MediaConfig | None] = None
    ability: AbilityConfig = field(default_factory=AbilityConfig)

    # 非 slice 的新字段（有默认值，可直接构造）。
    transport: TransportKindConfig = field(default_factory=TransportKindConfig)
    enabled_third_party_units: list[str] = field(default_factory=list)
    ability_source: str = "builtin"
    # 启动期 Ability 授权策略（部署方显式配置）。None = 不授予任何能力；
    # 策略只在 Agent spawn 时被核定并物化进关系库，运行期读取只认关系库事实，
    # 不重新读取本配置，也不把 manifest 模板当授权来源。
    ability_grant_policy: GrantPolicy | None = None
    # 仅进程内受信部署代码设置；不从 Skill 正文、annotations 或模型输入解析。
    mcp: Any = None

    # 观测端能力管理面（REST /api/v1）开关与认证。默认启用，本机观察端可以直接调用。
    # 回环请求视为受信；非回环请求必须携带 ``Authorization: Bearer <token>``。
    # CORS 只是浏览器策略，不是安全边界。公网或跨机部署把
    # ``GHRAH_SUBJECT_OBSERVER_HTTP_API_ENABLED`` 设为 false，或配置 token，
    # 并使用 TLS 或同源反代。
    observer_http_api_enabled: bool = True
    # 能力包导入：上传归档 → 解包校验 → 安装进 ``GHRAH_SUBJECT_ABILITY_INSTALL_ROOT``。
    # 解包与安装都在 Core；Subject 只负责把上传字节安全落盘并透传。
    ability_packages_install: bool = True
    #: 单个上传归档的体积上限（字节，默认 256 MiB）。
    #: 流式落盘、边写边判，内存占用不随文件变大。
    #: 这是**归档字节**口径，与 Core 的解压预算（总 1 GiB / 单文件 512 MiB /
    #: 20000 条目，见 ``ghrah.ability.package.archive.ArchiveLimits``）不联动；
    #: 调整本上限时须同时评估 Core 侧的解压预算。
    ability_upload_max_bytes: int = 256 << 20
    observer_http_api_token: str = ""
    observer_cors_origins: tuple[str, ...] = (
        "http://localhost:5173",
        "http://localhost:5180",
    )
    # 空值使用 agentconf 的默认库 ``~/.agentconf/config.db``。测试和特殊部署可指向别的文件。
    agentconf_db_path: str | None = None

    # private backing（init=False，__post_init__ 后必有值；保证 property 非 Optional）。
    _persistence: PersistenceConfig = field(init=False)
    _sandbox: SandboxUnitConfig = field(init=False)
    _manifest: ManifestConfig = field(init=False)
    _hitl: HITLPolicyConfig = field(init=False)
    _project: ProjectConfig = field(init=False)
    _recovery: RecoveryConfig = field(init=False)
    _room_filter: RoomFilterConfig = field(init=False)
    _plugin_trust: PluginTrustConfig = field(init=False)
    _taskstore: TaskStoreConfig = field(init=False)
    _media: MediaConfig = field(init=False)

    def __post_init__(
        self,
        persistence_slice: PersistenceConfig | None,
        sandbox_slice: SandboxUnitConfig | None,
        manifest_slice: ManifestConfig | None,
        hitl_slice: HITLPolicyConfig | None,
        project_slice: ProjectConfig | None,
        recovery_slice: RecoveryConfig | None,
        room_filter_slice: RoomFilterConfig | None,
        plugin_trust_slice: PluginTrustConfig | None,
        taskstore_slice: TaskStoreConfig | None,
        media_slice: MediaConfig | None,
    ) -> None:
        self._persistence = persistence_slice or PersistenceConfig(db_path=self.db_path)
        self._sandbox = sandbox_slice or SandboxUnitConfig(
            workspace_root=self.workspace_root,
            default_timeout=self.core.command_timeout,
        )
        self._manifest = manifest_slice or ManifestConfig(manifest_root=self.manifest_root)
        self._hitl = hitl_slice or self.hitl_policy
        # project slice：bootstrap_workspace_locator 为空时派生自 sandbox.workspace_root
        # + "/projects/default"（flat 兼容真相）。显式传入但 locator 为空的切片同样派生：
        # from_env() 总是构造 ProjectConfig，若不在这里补齐，首启会没有默认项目工作区。
        if project_slice is None:
            project_slice = ProjectConfig()
        if not project_slice.bootstrap_workspace_locator and self._sandbox.workspace_root:
            project_slice = ProjectConfig(
                bootstrap_workspace_locator=(
                    self._sandbox.workspace_root.rstrip("/") + "/projects/default"
                ),
                default_root_locator_template=project_slice.default_root_locator_template,
            )
        self._project = project_slice
        self._recovery = recovery_slice or RecoveryConfig()
        self._room_filter = room_filter_slice or RoomFilterConfig()
        self._plugin_trust = plugin_trust_slice or PluginTrustConfig()
        self._taskstore = taskstore_slice or TaskStoreConfig()
        self._media = media_slice or MediaConfig()

        from ghrah.ability.assembly import AbilitySourceMode

        self.ability_source = AbilitySourceMode.parse(self.ability_source).value
        if self.ability_grant_policy is not None:
            from ghrah.ability.access.policy import GrantPolicy

            if not isinstance(self.ability_grant_policy, GrantPolicy):
                raise TypeError("ability_grant_policy 必须是 GrantPolicy 或 None")

    # ── 只读 slice property（非 Optional，mypy strict 友好）──

    @property
    def persistence(self) -> PersistenceConfig:
        return self._persistence

    @property
    def core_db_path(self) -> str:
        """Core agent 链 sqlite 路径（聚合裁决 D-C：真相源在 Core 内建 backend）。

        与 subject 自身 db 同目录独立文件（``ghrah.db``）。registry 构造
        CoreUnit 的 persistence_factory 与 ledger 读侧投影共用本派生，
        保证读写同一文件。
        """
        return str(Path(self._persistence.db_path).parent / "ghrah.db")

    @property
    def sandbox(self) -> SandboxUnitConfig:
        return self._sandbox

    @property
    def manifest(self) -> ManifestConfig:
        return self._manifest

    @property
    def hitl(self) -> HITLPolicyConfig:
        return self._hitl

    @property
    def project(self) -> ProjectConfig:
        return self._project

    @property
    def recovery(self) -> RecoveryConfig:
        return self._recovery

    @property
    def room_filter(self) -> RoomFilterConfig:
        return self._room_filter

    @property
    def plugin_trust(self) -> PluginTrustConfig:
        return self._plugin_trust

    @property
    def taskstore(self) -> TaskStoreConfig:
        return self._taskstore

    @property
    def media(self) -> MediaConfig:
        return self._media

    @classmethod
    def from_env(cls) -> SubjectConfig:
        """从环境变量创建配置。

        环境变量命名规则：GHRAH_SUBJECT_<大写属性名>
        例如：GHRAH_SUBJECT_WORKSPACE_ROOT, GHRAH_SUBJECT_DB_PATH

        嵌套配置使用双下划线分隔：
        例如：GHRAH_SUBJECT_CORE_URL, GHRAH_SUBJECT_HITL_POLICY_WORKSPACE_ROOT

        - GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT（回退 GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT）
        - GHRAH_SUBJECT_HITL_WAIT_TIMEOUT（默认 -1。兼容旧审批变量及显式的旧命令超时）
        - GHRAH_SUBJECT_PERMISSION_AUTHORITY（默认 legacy，可选 shadow 或 v2）
        - GHRAH_SUBJECT_TRANSPORT_CORE_KIND / GHRAH_SUBJECT_TRANSPORT_OBSERVER_KIND
        - GHRAH_SUBJECT_ENABLED_UNITS（逗号分隔，第三方 Unit allowlist）
        - GHRAH_SUBJECT_PROJECT_BOOTSTRAP_WORKSPACE_LOCATOR
          （空→派生自 sandbox.workspace_root + "/projects/default"）
        - GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE
        - GHRAH_SUBJECT_RECOVERY_ENABLED
        - GHRAH_SUBJECT_RECOVERY_SUBJECT_ID
        - GHRAH_SUBJECT_RECOVERY_ON_UNKNOWN_WORKSPACE（resume|pause|drop）
        - GHRAH_SUBJECT_RECOVERY_RECONCILE_ON_START
        - GHRAH_SUBJECT_RECOVERY_BOOTSTRAP_DEFAULT_PROJECT
        - GHRAH_SUBJECT_PLUGIN_TRUST（逗号分隔，插件信任清单 plugin_id）
        - GHRAH_SUBJECT_TASKSTORE_ENABLED（任务归因内核 unit 挂载开关）
        - GHRAH_SUBJECT_TASKSTORE_DB（任务归因内核 sqlite 路径）
        - GHRAH_SUBJECT_ABILITY_SOURCE（能力来源，默认 builtin；仅接受 builtin）
        - GHRAH_SUBJECT_ABILITY_GRANT_POLICY（启动期授权策略的 JSON 文本；
          空 = 不授予任何能力，非法内容直接报错）
        - GHRAH_SUBJECT_OBSERVER_HTTP_API_ENABLED（观测端能力管理面开关，
          默认 true；设为 false 时只留 status，其余 /api/v1 返回 503）
        - GHRAH_SUBJECT_OBSERVER_HTTP_API_TOKEN（非回环请求的 Bearer token；
          回环部署可留空）
        - GHRAH_SUBJECT_OBSERVER_CORS_ORIGINS（逗号分隔的浏览器来源白名单）
        - GHRAH_SUBJECT_ROOM_FILTER_ENABLED
        - GHRAH_SUBJECT_ROOM_FILTER_ABILITIES（逗号分隔白名单能力名）
        - GHRAH_SUBJECT_MEDIA_ENABLED（项目级附件端点开关）
        - GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES（单文件上传上限字节数）
        - GHRAH_SUBJECT_MEDIA_ALLOWED_MIME_PREFIXES（逗号分隔 MIME 前缀白名单；
          显式置空表示不限制）
        - GHRAH_SUBJECT_MEDIA_RANGE_REQUESTS（是否支持 Range 分段读取）
        - GHRAH_SUBJECT_SAFE_EXTRA_COMMANDS（逗号/分号/空白分隔，追加基础命令 safe 白名单）
        - GHRAH_SUBJECT_SAFE_EXTRA_SUB_COMMANDS（base:sub1,sub2;base2:sub3 形状，
          追加子命令 safe 白名单；只增不减，保持 fail-closed）
        - GHRAH_SUBJECT_HITL_CONSECUTIVE_TIMEOUT_LIMIT / GHRAH_SUBJECT_HITL_DEGRADED_TIMEOUT
          （兼容旧环境，当前运行时已停用）
        - GHRAH_SUBJECT_ENVIRONMENT_INJECTION（环境信息注入开关，true/false）
        """
        wait_timeout = -1.0
        for name in (
            "GHRAH_SUBJECT_HITL_WAIT_TIMEOUT",
            "GHRAH_SUBJECT_ABILITY_HITL_TIMEOUT",
            "GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT",
        ):
            if (value := os.environ.get(name)) is not None:
                wait_timeout = _safe_float(value, -1.0, name)
                break
        hitl_policy = HITLPolicyConfig(
            wait_timeout=wait_timeout,
            auto_approve_abilities=os.environ.get(
                "GHRAH_SUBJECT_HITL_AUTO_APPROVE_ABILITIES", ""
            ).split(",")
            if os.environ.get("GHRAH_SUBJECT_HITL_AUTO_APPROVE_ABILITIES")
            else [],
            require_approval_by_default=os.environ.get(
                "GHRAH_SUBJECT_HITL_REQUIRE_APPROVAL", "true"
            ).lower()
            in ("true", "1", "yes"),
            allowed_paths=os.environ.get("GHRAH_SUBJECT_HITL_ALLOWED_PATHS", "").split(";")
            if os.environ.get("GHRAH_SUBJECT_HITL_ALLOWED_PATHS")
            else [],
            workspace_root=os.environ.get("GHRAH_SUBJECT_HITL_WORKSPACE_ROOT"),
            safe_extra_commands=_split_tokens(
                os.environ.get("GHRAH_SUBJECT_SAFE_EXTRA_COMMANDS", "")
            ),
            safe_extra_sub_commands=_parse_sub_commands(
                os.environ.get("GHRAH_SUBJECT_SAFE_EXTRA_SUB_COMMANDS", "")
            ),
            hitl_consecutive_timeout_limit=_safe_int(
                os.environ.get("GHRAH_SUBJECT_HITL_CONSECUTIVE_TIMEOUT_LIMIT", "0"),
                0,
                "GHRAH_SUBJECT_HITL_CONSECUTIVE_TIMEOUT_LIMIT",
            )
            or 0,
            hitl_degraded_timeout=_safe_float(
                os.environ.get("GHRAH_SUBJECT_HITL_DEGRADED_TIMEOUT", "30.0"),
                30.0,
                "GHRAH_SUBJECT_HITL_DEGRADED_TIMEOUT",
            ),
            environment_injection=os.environ.get(
                "GHRAH_SUBJECT_ENVIRONMENT_INJECTION", "false"
            ).lower()
            in ("true", "1", "yes"),
        )

        core = CoreTransportConfig(
            url=os.environ.get("GHRAH_SUBJECT_CORE_URL", "ws://localhost:4111/ws"),
            reconnect_interval=_safe_float(
                os.environ.get("GHRAH_SUBJECT_CORE_RECONNECT_INTERVAL", "5.0"),
                5.0,
                "GHRAH_SUBJECT_CORE_RECONNECT_INTERVAL",
            ),
            ping_interval=_safe_float(
                os.environ.get("GHRAH_SUBJECT_CORE_PING_INTERVAL", "30.0"),
                30.0,
                "GHRAH_SUBJECT_CORE_PING_INTERVAL",
            ),
            command_timeout=_safe_float(
                os.environ.get("GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT", "300.0"),
                300.0,
                "GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT",
            ),
            max_reconnect_attempts=_safe_int(
                os.environ.get("GHRAH_SUBJECT_CORE_MAX_RECONNECT_ATTEMPTS"),
                None,
                "GHRAH_SUBJECT_CORE_MAX_RECONNECT_ATTEMPTS",
            ),
            cluster_id=os.environ.get("GHRAH_SUBJECT_CORE_CLUSTER_ID", "default"),
        )

        # sandbox default_timeout：专用 env，未设置时回退到 core.command_timeout（向后兼容）
        sandbox_default_timeout_env = os.environ.get("GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT")
        if sandbox_default_timeout_env:
            sandbox_default_timeout = _safe_float(
                sandbox_default_timeout_env,
                core.command_timeout,
                "GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT",
            )
        else:
            sandbox_default_timeout = core.command_timeout

        transport = TransportKindConfig(
            core=os.environ.get("GHRAH_SUBJECT_TRANSPORT_CORE_KIND", "websocket"),
            observer=os.environ.get("GHRAH_SUBJECT_TRANSPORT_OBSERVER_KIND", "websocket"),
        )

        enabled_third_party_units = [
            u.strip()
            for u in os.environ.get("GHRAH_SUBJECT_ENABLED_UNITS", "").split(",")
            if u.strip()
        ]

        workspace_root = os.environ.get(
            "GHRAH_SUBJECT_WORKSPACE_ROOT", os.path.expanduser("~/ghrah-workspace")
        )

        # project slice：bootstrap_workspace_locator 空时由 __post_init__ 派生。
        project_bootstrap_workspace_locator = os.environ.get(
            "GHRAH_SUBJECT_PROJECT_BOOTSTRAP_WORKSPACE_LOCATOR", ""
        )
        project_default_root_locator_template = os.environ.get(
            "GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE",
            "~/.ghrah/projects/{project_id}",
        )
        project_slice = ProjectConfig(
            bootstrap_workspace_locator=project_bootstrap_workspace_locator,
            default_root_locator_template=project_default_root_locator_template,
        )

        # recovery slice
        _on_unknown_raw = os.environ.get(
            "GHRAH_SUBJECT_RECOVERY_ON_UNKNOWN_WORKSPACE", "pause"
        ).lower()
        try:
            on_unknown_workspace = RecoveryAction(_on_unknown_raw)
        except ValueError:
            logger.warning(
                "Invalid RecoveryAction for "
                "GHRAH_SUBJECT_RECOVERY_ON_UNKNOWN_WORKSPACE=%r, using default PAUSE",
                _on_unknown_raw,
            )
            on_unknown_workspace = RecoveryAction.PAUSE
        recovery_slice = RecoveryConfig(
            enabled=os.environ.get("GHRAH_SUBJECT_RECOVERY_ENABLED", "true").lower()
            in ("true", "1", "yes"),
            subject_id=os.environ.get("GHRAH_SUBJECT_RECOVERY_SUBJECT_ID", "default"),
            on_unknown_workspace=on_unknown_workspace,
            reconcile_on_start=os.environ.get(
                "GHRAH_SUBJECT_RECOVERY_RECONCILE_ON_START", "true"
            ).lower()
            in ("true", "1", "yes"),
            bootstrap_default_project=os.environ.get(
                "GHRAH_SUBJECT_RECOVERY_BOOTSTRAP_DEFAULT_PROJECT", "true"
            ).lower()
            in ("true", "1", "yes"),
        )

        # room_filter slice
        room_filter_slice = RoomFilterConfig(
            enabled=os.environ.get("GHRAH_SUBJECT_ROOM_FILTER_ENABLED", "true").lower()
            in ("true", "1", "yes"),
            abilities=tuple(
                a.strip()
                for a in os.environ.get(
                    "GHRAH_SUBJECT_ROOM_FILTER_ABILITIES", "conversation,end_task"
                ).split(",")
                if a.strip()
            ),
        )

        # plugin_trust slice（供 verify 默认模式与装配链挂载期强制执行）
        plugin_trust_slice = PluginTrustConfig(
            discoverable=[
                p.strip()
                for p in os.environ.get("GHRAH_SUBJECT_PLUGIN_TRUST", "").split(",")
                if p.strip()
            ],
        )

        # taskstore slice（任务归因内核）
        taskstore_slice = TaskStoreConfig(
            enabled=os.environ.get("GHRAH_SUBJECT_TASKSTORE_ENABLED", "true").lower()
            in ("true", "1", "yes"),
            db_path=os.environ.get(
                "GHRAH_SUBJECT_TASKSTORE_DB", os.path.expanduser("~/.ghrah/taskstore.sqlite3")
            ),
        )

        # media slice（项目级附件库）
        media_allowed_prefixes_raw = os.environ.get("GHRAH_SUBJECT_MEDIA_ALLOWED_MIME_PREFIXES")
        media_slice = MediaConfig(
            enabled=os.environ.get("GHRAH_SUBJECT_MEDIA_ENABLED", "true").lower()
            in ("true", "1", "yes"),
            max_upload_bytes=_safe_int(
                os.environ.get("GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES"),
                64 * 1024 * 1024,
                "GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES",
            )
            or 0,
            allowed_mime_prefixes=(
                tuple(
                    prefix.strip().lower()
                    for prefix in media_allowed_prefixes_raw.split(",")
                    if prefix.strip()
                )
                if media_allowed_prefixes_raw is not None
                else MediaConfig().allowed_mime_prefixes
            ),
            range_requests=os.environ.get("GHRAH_SUBJECT_MEDIA_RANGE_REQUESTS", "true").lower()
            in ("true", "1", "yes"),
        )

        if os.environ.get("GHRAH_SUBJECT_SKILL_ROOT"):
            logger.warning(
                "GHRAH_SUBJECT_SKILL_ROOT has been retired; install Skills as v1 Ability packages"
            )

        # 启动期授权策略：env 内联 JSON（不新开策略文件），非法内容直接报错。
        grant_policy_raw = os.environ.get("GHRAH_SUBJECT_ABILITY_GRANT_POLICY", "").strip()
        ability_grant_policy = None
        if grant_policy_raw:
            from ghrah.ability.access.policy import GrantPolicy

            ability_grant_policy = GrantPolicy.from_json(grant_policy_raw)

        return cls(
            workspace_root=workspace_root,
            db_path=os.environ.get(
                "GHRAH_SUBJECT_DB_PATH", os.path.expanduser("~/.ghrah/subject.db")
            ),
            manifest_root=os.environ.get(
                "GHRAH_SUBJECT_MANIFEST_ROOT", os.path.expanduser("~/.ghrah/manifests")
            ),
            hitl_policy=hitl_policy,
            core=core,
            log_level=os.environ.get("GHRAH_SUBJECT_LOG_LEVEL", "INFO"),
            log_levels=os.environ.get("GHRAH_SUBJECT_LOG_LEVELS", ""),
            log_file=os.environ.get("GHRAH_SUBJECT_LOG_FILE", ""),
            # slice 显式传入（保证 env 优先级；persistence/manifest/hitl 由 flat 派生）
            sandbox_slice=SandboxUnitConfig(
                workspace_root=workspace_root,
                default_timeout=sandbox_default_timeout,
                shell_backend=cast(
                    Literal["native", "bubblewrap"],
                    os.environ.get("GHRAH_SUBJECT_SHELL_BACKEND", "native"),
                ),
                shell_runtime_roots=json.loads(
                    os.environ.get("GHRAH_SUBJECT_SHELL_RUNTIME_ROOTS", "[]")
                ),
            ),
            transport=transport,
            enabled_third_party_units=enabled_third_party_units,
            ability_source=os.environ.get("GHRAH_SUBJECT_ABILITY_SOURCE", "builtin"),
            ability=AbilityConfig(
                install_root=os.environ.get("GHRAH_SUBJECT_ABILITY_INSTALL_ROOT"),
                filesystem_roots=json.loads(
                    os.environ.get("GHRAH_SUBJECT_ABILITY_FILESYSTEM_ROOTS", "[]")
                ),
                permission_authority=cast(
                    Literal["legacy", "shadow", "v2"],
                    os.environ.get("GHRAH_SUBJECT_PERMISSION_AUTHORITY", "legacy"),
                ),
            ),
            mcp=os.environ.get("GHRAH_SUBJECT_MCP_ENABLED", "true").lower() in ("true", "1", "yes"),
            project_slice=project_slice,
            recovery_slice=recovery_slice,
            room_filter_slice=room_filter_slice,
            plugin_trust_slice=plugin_trust_slice,
            taskstore_slice=taskstore_slice,
            media_slice=media_slice,
            ability_grant_policy=ability_grant_policy,
            observer_http_api_enabled=os.environ.get(
                "GHRAH_SUBJECT_OBSERVER_HTTP_API_ENABLED", "true"
            ).lower()
            in ("true", "1", "yes"),
            observer_http_api_token=os.environ.get("GHRAH_SUBJECT_OBSERVER_HTTP_API_TOKEN", ""),
            observer_cors_origins=tuple(
                item.strip()
                for item in os.environ.get(
                    "GHRAH_SUBJECT_OBSERVER_CORS_ORIGINS",
                    "http://localhost:5173,http://localhost:5180",
                ).split(",")
                if item.strip()
            ),
            agentconf_db_path=os.environ.get("GHRAH_SUBJECT_AGENTCONF_DB_PATH") or None,
            ability_packages_install=os.environ.get(
                "GHRAH_SUBJECT_ABILITY_PACKAGES_INSTALL", "true"
            ).lower()
            in ("true", "1", "yes"),
            ability_upload_max_bytes=_env_positive_int(
                "GHRAH_SUBJECT_ABILITY_UPLOAD_MAX_BYTES", 256 << 20
            ),
        )


# 别名兼容：CoreConnectionConfig → CoreTransportConfig（改名，保留旧名供外部引用）
CoreConnectionConfig = CoreTransportConfig
