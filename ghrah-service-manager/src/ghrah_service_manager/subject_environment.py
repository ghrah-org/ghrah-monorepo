# SPDX-License-Identifier: Apache-2.0
"""核验服务声明并传递启动输入。路径、日志和业务默认值由应用解释。"""

import logging
from collections.abc import Mapping
from pathlib import Path

from .agent_intents import protected_paths, resolve_data_dir

PREFIX = "GHRAH_SUBJECT_"
OWNER = ("ghrah-subject", "subject")
ALLOWED = frozenset(
    PREFIX + key
    for key in (
        "DB_PATH",
        "PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE",
        "WORKSPACE_ROOT",
        "ABILITY_INSTALL_ROOT",
        "AGENTCONF_DB_PATH",
        "LOG_LEVEL",
    )
)


def declaration(provider: dict, value: object) -> tuple[str, ...]:
    """只允许已核验的服务定义从自身默认制品申请公开的环境键。"""
    if provider.get("definition") != OWNER or not provider["launch"]["module"]:
        raise ValueError("launch_inputs 不属于获准的服务定义")
    if not isinstance(value, dict) or value.keys() != {"schema", "environment"}:
        raise ValueError("launch_inputs 需要 schema 和 environment")
    if type(value["schema"]) is not int or value["schema"] != 1:
        raise ValueError("launch_inputs 仅支持整数版本 1")
    keys = value["environment"]
    if (
        not isinstance(keys, list)
        or any(not isinstance(key, str) or key not in ALLOWED for key in keys)
        or len(keys) != len(set(keys))
    ):
        raise ValueError("launch_inputs.environment 包含未授权或重复的键")
    return tuple(keys)


def configure(
    providers: dict[str, dict],
    settings: dict[str, dict],
    environment: Mapping[str, str],
    *,
    manifest: Path,
    initial: tuple[str, ...],
    policy: dict | None,
    policy_dir: Path | None,
) -> tuple[dict[str, tuple[tuple[str, str], ...]], Path | None]:
    """在创建进程前选择唯一接收方。声明错误时禁止降级到旧配置路径。"""
    owners = [key for key, item in providers.items() if "launch_keys" in item]
    if not owners:
        return _compat(providers, settings, environment, manifest, initial, policy)
    if len(owners) != 1:
        raise ValueError("launch_inputs 必须有唯一接收方")
    owner = owners[0]
    if any(
        key != owner
        and (item.get("definition") == OWNER or item["launch"]["module"] == "ghrah_subject")
        for key, item in providers.items()
    ):
        raise ValueError("不能混用多个 Subject 启动入口")
    if owner not in initial or (policy and policy["subject"] != owner):
        raise ValueError("launch_inputs 接收方须为开机服务并匹配管理策略")
    provider = providers[owner]
    keys = provider["launch_keys"]
    selected = []
    for key in keys:
        if key in environment:
            value = environment[key]
            if not isinstance(value, str) or "\0" in value:
                raise ValueError(f"{key} 不是有效的环境字符串")
            selected.append((key, value))
    for key in sorted(environment):
        if key.startswith(PREFIX) and key not in keys:
            logging.getLogger(__name__).warning("服务未申请环境键 %s", key)
    protected = []
    inputs = {
        "schema": 1,
        "base_dir": str(Path.cwd()),
        "manifest": str(manifest.resolve()),
        "environment": [key for key, _ in selected],
        "init_protected": protected,
    }
    intent = None
    if policy:
        # 只读管理器负责的意图目录。应用数据库的实际位置由接收方核对。
        data = settings.get(owner, {}).get("data_dir")
        shared = resolve_data_dir(data, None)
        intent = resolve_data_dir(policy.get("data_dir", data), shared)
        inputs["intent_dir"] = str(intent)
        protected.extend(protected_paths(intent, shared))
    if policy_dir is not None and str(policy_dir) not in protected:
        protected.append(str(policy_dir))
    provider["launch_inputs"] = inputs
    return {owner: tuple(selected)}, intent


def _compat(providers, settings, environment, manifest, initial, policy):
    """旧组合保留原装配逻辑。独立制品没有旧适配器，不能静默丢弃旧配置。"""
    if any(
        item.get("definition") == OWNER and item["launch"]["module"] != "ghrah_subject"
        for item in providers.values()
    ):
        raise ValueError("新服务须声明 launch_inputs，旧入口请使用配套的旧管理器")
    if not any(item["launch"]["module"] == "ghrah_subject" for item in providers.values()):
        if not policy:
            return {}, None
        default = settings.get(policy["subject"], {}).get("data_dir")
        return {}, resolve_data_dir(policy.get("data_dir", default), None)
    try:
        import ghrah_service_manager_legacy as legacy
    except ModuleNotFoundError as exc:
        if exc.name != "ghrah_service_manager_legacy":
            raise
        raise ValueError("旧 Subject 缺少 launch_inputs 声明，请使用配套的旧管理器") from exc
    template = (policy["subject"], policy["template"]) if policy else None
    launch, databases = legacy.configure(
        providers,
        settings,
        environment,
        manifest=manifest,
        initial=initial,
        agent_template=template,
    )
    intent = None
    if policy:
        subject = policy["subject"]
        intent = legacy.intent_directory(
            providers[subject], settings.get(subject, {}), databases.get(subject), policy
        )
    return launch, intent
