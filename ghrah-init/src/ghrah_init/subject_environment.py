"""在装配阶段准备 Subject 环境，并为独立服务投影所需路径。"""

import logging
from collections.abc import Mapping
from pathlib import Path

PREFIX = "GHRAH_SUBJECT_"
SUBJECT_MODULE = "ghrah_subject"
CORE_MODULE = "ghrah_subject.agent_runtime.core_management"
AGENTCONF_MODULES = {
    CORE_MODULE,
    "ghrah_agentconf_client",
    "ghrah_subject.agent_runtime.project_worker",
}


def _project_path(settings: dict, field: str, path: Path, source: str) -> None:
    value = settings.get(field)
    if value is not None and (
        not isinstance(value, str)
        or not value.strip()
        or "\0" in value
        or Path(value).expanduser().resolve() != path
    ):
        raise ValueError(f"{field} 与 {source} 冲突")
    settings[field] = str(path)


def configure(
    providers: dict[str, dict], settings: dict[str, dict], environment: Mapping[str, str]
) -> tuple[dict[str, tuple[tuple[str, str], ...]], dict[str, Path]]:
    """按 Subject 的配置契约预检输入，返回启动环境和已解析的库位置。"""
    subjects = [
        key for key, item in providers.items() if item["launch"]["module"] == SUBJECT_MODULE
    ]
    if not subjects:
        return {}, {}

    try:
        from ghrah_subject.config import ABILITY_ROOT, AGENTCONF_DB, ENV_KEYS, SubjectConfig
    except ModuleNotFoundError as exc:
        if exc.name != SUBJECT_MODULE:
            raise
        raise ValueError("发行版声明了尚未安装的 Subject 组件") from exc

    selected = {key: environment[key] for key in ENV_KEYS if key in environment}
    if selected and len(subjects) > 1:
        raise ValueError("同一发行版声明了多个 Subject，环境变量的归属不明确")
    for key in sorted(environment.keys() - ENV_KEYS):
        if key.startswith(PREFIX):
            logging.getLogger(__name__).warning("当前发行版未使用旧配置项 %s", key)

    databases = {}
    launch_environments = {}
    for subject in subjects:
        config = SubjectConfig.from_env(settings.get(subject, {}), selected)
        databases[subject] = config.database
        launch_environments[subject] = config.launch_environment(selected)
        if len(subjects) != 1:
            continue
        for key, item in providers.items():
            module = item["launch"]["module"]
            if config.agentconf_db_path is not None and module in AGENTCONF_MODULES:
                _project_path(
                    settings.setdefault(key, {}),
                    "agentconf_db_path",
                    config.agentconf_db_path,
                    AGENTCONF_DB
                    if AGENTCONF_DB in selected
                    else f"settings.{subject}.agentconf_db_path",
                )
            if config.ability_install_root is not None and module == CORE_MODULE:
                _project_path(
                    settings.setdefault(key, {}),
                    "ability_install_root",
                    config.ability_install_root,
                    ABILITY_ROOT
                    if ABILITY_ROOT in selected
                    else f"settings.{subject}.ability_install_root",
                )
    return launch_environments, databases
