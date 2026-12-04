"""将启动配置和实际 Workspace 策略投影到受权的只读设置页。"""

from collections.abc import Mapping
from pathlib import Path

from agentconf import AgentsConfig

from .config import (
    ABILITY_ROOT,
    AGENTCONF_DB,
    DB_PATH,
    PROJECT_TEMPLATE,
    WORKSPACE_ROOT,
    SubjectConfig,
)
from .workspace_store import FILE as WORKSPACE_DB_FILE
from .workspaces import Workspaces

ACTION = "instance_storage_read"
ROUTE = "/api/subject/instance-storage"


def manifest_source(key: str) -> str:
    """标明发行版清单中的配置字段。"""
    return f"发行版清单 · {key}"


def path_sources(settings: dict, environment: Mapping[str, str], field: str, key: str) -> list[str]:
    """按已通过一致性校验的输入记录来源。"""
    return [
        *(
            [manifest_source(f"settings.{settings['service_id']}.{field}")]
            if field in settings
            else []
        ),
        *([f"环境变量 · {key}"] if key in environment else []),
    ]


def directory(label: str, owner: str, path: Path | None, sources: list[str]) -> dict:
    """只公开业务用途、所有者、有效位置和来源标签。"""
    return {
        "label": label,
        "owner": owner,
        "path": str(path) if path is not None else None,
        "sources": sources,
    }


def report(
    config: SubjectConfig,
    settings: dict,
    environment: Mapping[str, str],
    workspaces: Workspaces,
) -> dict:
    """从本次启动的解析结果读取实例目录及 Workspace 路径边界。"""
    metadata = settings.get("instance_storage", {})
    service = settings["service_id"]
    database = path_sources(settings, environment, "data_dir", DB_PATH)
    project = path_sources(settings, environment, "project_data_root", PROJECT_TEMPLATE) or [
        "默认值 · 由 Subject 数据库目录派生"
    ]
    managed = path_sources(settings, environment, "workspace_root", WORKSPACE_ROOT)
    ability = path_sources(settings, environment, "ability_install_root", ABILITY_ROOT)
    agentconf = path_sources(settings, environment, "agentconf_db_path", AGENTCONF_DB)
    paths = [
        directory("Subject 数据库", service, config.database, database),
        directory("Project 持久化根", service, config.project_data_root, project),
        directory(
            "Project Workspace 配置库路径模板",
            service,
            config.project_data_root / "{project_id}" / WORKSPACE_DB_FILE,
            project,
        ),
        directory("托管 Workspace 根", service, config.managed_workspace_root, managed),
        *metadata.get("paths", []),
    ]
    if settings.get("template_management") and not settings.get("agentconf_catalog"):
        paths.append(
            directory(
                "Agentconf 数据库",
                service,
                config.agentconf_db_path
                or Path(AgentsConfig.DEFAULT_DB_PATH).expanduser().resolve(),
                agentconf or ["默认值 · Agentconf"],
            )
        )
    if config.ability_install_root is not None and not any(
        row["label"] == "能力包安装根" for row in paths
    ):
        paths.append(directory("能力包配置根", service, config.ability_install_root, ability))

    declared_roots = {
        Path(value).expanduser().resolve() for value in settings.get("workspace_roots", [])
    }
    allowed = []
    for root in workspaces.allowed_roots:
        sources = [*managed] if root == config.managed_workspace_root else []
        if root in declared_roots:
            sources.append(manifest_source(f"settings.{service}.workspace_roots"))
        allowed.append({"path": str(root), "sources": sources})

    explicit = {
        Path(value).expanduser().resolve()
        for value in settings.get("workspace_protected_roots", [])
    }
    protected = []
    for root in dict.fromkeys(workspaces.protected):
        sources = []
        if root in explicit:
            sources.append(manifest_source(f"settings.{service}.workspace_protected_roots"))
        if root == config.project_data_root:
            sources.extend(project)
        elif root == config.database or root == config.database.parent and "data_dir" in settings:
            sources.extend(database)
        if root == config.ability_install_root:
            sources.extend(ability)
        if root == config.agentconf_db_path:
            sources.extend(agentconf)
        if str(root) in metadata.get("init_protected", []):
            sources.append("自动保护 · Init 运行意图库")
        protected.append({"path": str(root), "sources": sources or ["自动保护 · Subject 持久数据"]})

    return {
        "manifest": metadata.get("manifest"),
        "paths": paths,
        "workspace": {"allowed": allowed, "protected": protected},
    }
