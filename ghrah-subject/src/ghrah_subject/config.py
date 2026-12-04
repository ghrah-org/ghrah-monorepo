"""Subject 持有的受信配置及旧版环境变量入口。"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .workspace_store import FILE as WORKSPACE_DB_FILE

DB_PATH = "GHRAH_SUBJECT_DB_PATH"
PROJECT_TEMPLATE = "GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE"
WORKSPACE_ROOT = "GHRAH_SUBJECT_WORKSPACE_ROOT"
ABILITY_ROOT = "GHRAH_SUBJECT_ABILITY_INSTALL_ROOT"
AGENTCONF_DB = "GHRAH_SUBJECT_AGENTCONF_DB_PATH"
LOG_LEVEL = "GHRAH_SUBJECT_LOG_LEVEL"
ENV_KEYS = (DB_PATH, PROJECT_TEMPLATE, WORKSPACE_ROOT, ABILITY_ROOT, AGENTCONF_DB, LOG_LEVEL)


def _path(value: object, field: str) -> Path:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{field} 必须为非空路径")
    try:
        return Path(value).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"无法解析 {field}") from exc


def _paths(settings: Mapping[str, object], field: str) -> tuple[Path, ...]:
    values = settings.get(field, [])
    if not isinstance(values, list):
        raise ValueError(f"{field} 必须是目录列表")
    return tuple(dict.fromkeys(_path(value, field) for value in values))


def _choose[T](configured: T | None, env: T | None, field: str, key: str) -> T | None:
    if configured is not None and env is not None and configured != env:
        raise ValueError(f"{field} 与 {key} 冲突")
    return configured if configured is not None else env


def _configured_path(settings: Mapping[str, object], field: str) -> Path | None:
    value = settings.get(field)
    return _path(value, field) if value is not None else None


def _env_path(environment: Mapping[str, str], key: str) -> Path | None:
    value = environment.get(key)
    return _path(value, key) if value is not None else None


def _project_root(template: str) -> Path:
    if "://" in template:
        locator = urlsplit(template)
        if locator.scheme != "file" or locator.netloc or locator.query or locator.fragment:
            raise ValueError(f"{PROJECT_TEMPLATE} 必须使用本机文件路径")
        template = unquote(locator.path)
    if (
        Path(template).name != "{project_id}"
        or template.count("{") != 1
        or template.count("}") != 1
    ):
        raise ValueError(f"{PROJECT_TEMPLATE} 必须以 /{{project_id}} 结尾")
    parent = Path(template).parent
    if parent.expanduser().is_symlink():
        raise ValueError(f"{PROJECT_TEMPLATE} 的项目数据根不能是符号链接")
    return _path(str(parent), PROJECT_TEMPLATE)


def _log_level(configured: object, env: str | None) -> int:
    levels = logging.getLevelNamesMapping()
    if configured is not None and (
        not isinstance(configured, str) or configured.upper() not in levels
    ):
        raise ValueError("log_level 不是有效的日志级别")
    if env is not None and env.upper() not in levels:
        raise ValueError(f"{LOG_LEVEL} 不是有效的日志级别")
    config_level = levels[configured.upper()] if isinstance(configured, str) else None
    env_level = levels[env.upper()] if env is not None else None
    selected = _choose(config_level, env_level, "log_level", LOG_LEVEL)
    return selected if selected is not None else logging.INFO


@dataclass(frozen=True, slots=True)
class SubjectConfig:
    """启动期解析的目录和日志设置。"""

    database: Path
    project_data_root: Path
    managed_workspace_root: Path | None
    workspace_roots: tuple[Path, ...]
    workspace_protected_roots: tuple[Path, ...]
    ability_install_root: Path | None
    agentconf_db_path: Path | None
    log_level: int

    @classmethod
    def from_env(
        cls, settings: Mapping[str, object], environment: Mapping[str, str]
    ) -> SubjectConfig:
        """以相同规则读取 TOML 服务配置与已准入的环境变量。"""
        data_dir = _configured_path(settings, "data_dir")
        database = _choose(
            data_dir / "project.sqlite3" if data_dir else None,
            _env_path(environment, DB_PATH),
            "data_dir",
            DB_PATH,
        )
        if database is None or database.is_dir():
            raise ValueError(f"data_dir 或 {DB_PATH} 须确定 Subject 数据库文件")
        default_project_root = database.parent / "projects"
        template = environment.get(PROJECT_TEMPLATE)
        project_root = (
            _choose(
                _configured_path(settings, "project_data_root"),
                _project_root(template) if template is not None else None,
                "project_data_root",
                PROJECT_TEMPLATE,
            )
            or default_project_root
        )
        if project_root != default_project_root and any(
            default_project_root.glob(f"*/{WORKSPACE_DB_FILE}")
        ):
            raise ValueError("现有 Project 已有 Workspace 数据，变更项目根前须显式迁移")
        managed_root = _choose(
            _configured_path(settings, "workspace_root"),
            _env_path(environment, WORKSPACE_ROOT),
            "workspace_root",
            WORKSPACE_ROOT,
        )
        workspace_roots = _paths(settings, "workspace_roots")
        if managed_root is not None:
            workspace_roots = tuple(dict.fromkeys((managed_root, *workspace_roots)))
        ability_root = _choose(
            _configured_path(settings, "ability_install_root"),
            _env_path(environment, ABILITY_ROOT),
            "ability_install_root",
            ABILITY_ROOT,
        )
        agentconf = _choose(
            _configured_path(settings, "agentconf_db_path"),
            _env_path(environment, AGENTCONF_DB),
            "agentconf_db_path",
            AGENTCONF_DB,
        )
        protected = (
            *((data_dir,) if data_dir is not None else ()),
            project_root,
            *_paths(settings, "workspace_protected_roots"),
            *(path for path in (ability_root, agentconf) if path is not None),
        )
        return cls(
            database,
            project_root,
            managed_root,
            workspace_roots,
            tuple(dict.fromkeys(protected)),
            ability_root,
            agentconf,
            _log_level(settings.get("log_level"), environment.get(LOG_LEVEL)),
        )

    def launch_environment(self, source: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
        """只物化已提供的 Subject 环境键，固定路径与配置解释。"""
        values = {
            DB_PATH: self.database,
            PROJECT_TEMPLATE: self.project_data_root / "{project_id}",
            WORKSPACE_ROOT: self.managed_workspace_root,
            ABILITY_ROOT: self.ability_install_root,
            AGENTCONF_DB: self.agentconf_db_path,
            LOG_LEVEL: logging.getLevelName(self.log_level),
        }
        return tuple(
            (key, str(value))
            for key, value in values.items()
            if key in source and value is not None
        )
