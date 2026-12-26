# SPDX-License-Identifier: Apache-2.0
"""为旧发行组合保留 Subject 配置解释与跨服务路径投影。"""

import logging
from collections.abc import Mapping
from pathlib import Path

from ghrah_service_manager.agent_intents import FILE as INTENT_DATABASE
from ghrah_service_manager.agent_intents import protected_paths as agent_intent_paths
from ghrah_service_manager.agent_intents import resolve_data_dir

PREFIX = "GHRAH_SUBJECT_"
SUBJECT_MODULE = "ghrah_subject"
CORE_MODULE = "ghrah.project_runtime.core_management"
AGENTCONF_MODULE = "ghrah_agentconf_client"
PROJECT_WORKER_MODULE = "ghrah_subject.agent_runtime.project_worker"
AGENTCONF_MODULES = {CORE_MODULE, AGENTCONF_MODULE, PROJECT_WORKER_MODULE}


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
    providers: dict[str, dict],
    settings: dict[str, dict],
    environment: Mapping[str, str],
    *,
    manifest: Path,
    initial: tuple[str, ...],
    agent_template: tuple[str, str] | None,
) -> tuple[dict[str, tuple[tuple[str, str], ...]], dict[str, Path]]:
    """按 Subject 的配置契约预检输入，返回启动环境和已解析的库位置。"""
    subjects = [
        key for key, item in providers.items() if item["launch"]["module"] == SUBJECT_MODULE
    ]
    if not subjects:
        return {}, {}

    try:
        from ghrah_subject.config import ABILITY_ROOT, AGENTCONF_DB, ENV_KEYS, SubjectConfig
        from ghrah_subject.storage_settings import path_sources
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
        projected = {}
        for key, item in providers.items():
            module = item["launch"]["module"]
            for field, env_key, value, modules in (
                ("agentconf_db_path", AGENTCONF_DB, config.agentconf_db_path, AGENTCONF_MODULES),
                ("ability_install_root", ABILITY_ROOT, config.ability_install_root, {CORE_MODULE}),
            ):
                if len(subjects) != 1 or value is None or module not in modules:
                    continue
                target = settings.setdefault(key, {})
                sources = path_sources({**target, "service_id": key}, {}, field, env_key)
                sources.extend(
                    path_sources(
                        {**settings.get(subject, {}), "service_id": subject},
                        selected,
                        field,
                        env_key,
                    )
                )
                _project_path(
                    target,
                    field,
                    value,
                    env_key if env_key in selected else f"settings.{subject}.{field}",
                )
                projected[key, field] = sources
        active = initial
        if agent_template is not None:
            manager, worker = agent_template
            if manager == subject and worker in providers and worker not in initial:
                active = (*initial, worker)
        providers[subject]["instance_storage"] = {
            "manifest": str(manifest.resolve()),
            "paths": _instance_paths(providers, settings, active, projected),
        }
    return launch_environments, databases


def _instance_paths(
    providers: dict[str, dict],
    settings: dict[str, dict],
    initial: tuple[str, ...],
    projected: dict[tuple[str, str], list[str]],
) -> list[dict]:
    from agentconf import AgentsConfig
    from ghrah_subject.storage_settings import directory, manifest_source

    paths = []
    for key in initial:
        module = providers[key]["launch"]["module"]
        config = settings.get(key, {})
        if module == CORE_MODULE:
            data = config.get("data_dir")
            if isinstance(data, str) and data:
                paths.append(
                    directory(
                        "Core 数据库",
                        key,
                        (Path(data) / "core.sqlite3").resolve(),
                        [manifest_source(f"settings.{key}.data_dir")],
                    )
                )
            install = config.get("ability_install_root")
            if isinstance(install, str) and install:
                paths.append(
                    directory(
                        "能力包安装根",
                        key,
                        Path(install).resolve(),
                        projected.get(
                            (key, "ability_install_root"),
                            [manifest_source(f"settings.{key}.ability_install_root")],
                        ),
                    )
                )
        agentconf = config.get("agentconf_db_path")
        if (
            module == AGENTCONF_MODULE
            or module == CORE_MODULE
            and config.get("agentconf_mcp", agentconf is not None)
            or module == PROJECT_WORKER_MODULE
            and config.get("model_mode", "agentconf") == "agentconf"
        ):
            if agentconf is not None and not isinstance(agentconf, str):
                continue
            paths.append(
                directory(
                    "Agentconf 数据库",
                    key,
                    Path(agentconf or AgentsConfig.DEFAULT_DB_PATH).expanduser().resolve(),
                    projected.get(
                        (key, "agentconf_db_path"),
                        [manifest_source(f"settings.{key}.agentconf_db_path")]
                        if agentconf
                        else ["默认值 · Agentconf"],
                    ),
                )
            )
    return paths


def intent_directory(provider: dict, settings: dict, database: Path | None, policy: dict) -> Path:
    """按实际 Subject 数据库推导意图库位置，并保护两者共用的目录。"""
    subject_dir = database.parent if database is not None else None
    default = str(subject_dir) if subject_dir else settings.get("data_dir")
    directory = resolve_data_dir(policy.get("data_dir", default), subject_dir)
    if subject_dir is not None:
        _record_intents(provider, directory, subject_dir, "data_dir" in policy)
    return directory


def _record_intents(provider: dict, intent_dir: Path, subject_dir: Path, explicit: bool) -> None:
    """投影 Init 运行意图的文件位置和自动保护项。"""
    from ghrah_subject.storage_settings import directory, manifest_source

    storage = provider["instance_storage"]
    storage["init_protected"] = agent_intent_paths(intent_dir, subject_dir)
    storage["paths"].append(
        directory(
            "Agent 运行意图库",
            "init",
            intent_dir / INTENT_DATABASE,
            [
                manifest_source("project_agents.data_dir")
                if explicit
                else "默认值 · 由 Subject 数据库目录派生"
            ],
        )
    )
