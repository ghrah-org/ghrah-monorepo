"""组件本地的 Agent 配置与 Agentconf 只读查找。"""

import sqlite3
import tomllib
from dataclasses import dataclass
from pathlib import Path

from agentconf import AgentsConfig
from agentconf.models.resolved import ResolvedModelEndpoint


class ConfigurationError(ValueError):
    """可安全出现在服务就绪回执中的配置错误。"""


@dataclass(frozen=True, slots=True)
class AgentSettings:
    """组件提供显示身份、提示词和 Agentconf 端点引用。"""

    name: str
    system_prompt: str
    endpoint_name: str
    agentconf_db_path: Path | None


def _read(path: Path) -> dict:
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    fields = {"agent": {"name", "system_prompt"}, "model": {"endpoint_name", "agentconf_db_path"}}
    if set(data) - fields.keys() or any(
        not isinstance(values, dict) or set(values) - fields[table]
        for table, values in data.items()
    ):
        raise ConfigurationError("Agent 配置含未知字段，请使用 agent 和 model 表")
    return data


def load_settings(path: Path) -> AgentSettings:
    """先读受信默认配置，再应用同目录的本地覆盖。"""
    local = path.with_name(f"{path.stem}.local{path.suffix}")
    try:
        config = _read(path)
        try:
            overrides = _read(local)
        except FileNotFoundError:
            overrides = {}
    except (OSError, ValueError) as exc:
        if isinstance(exc, ConfigurationError):
            raise
        raise ConfigurationError("无法读取 Agent 组件配置") from exc
    agent = {**config.get("agent", {}), **overrides.get("agent", {})}
    model = {**config.get("model", {}), **overrides.get("model", {})}
    name, prompt, endpoint = (
        agent.get("name"),
        agent.get("system_prompt", ""),
        model.get("endpoint_name"),
    )
    if (
        not all(isinstance(value, str) for value in (name, prompt, endpoint))
        or not name.strip()
        or not endpoint.strip()
    ):
        raise ConfigurationError("Agent 配置需要显示名称和 Agentconf 端点名")
    location = model.get("agentconf_db_path")
    if location is not None and (not isinstance(location, str) or not location.strip()):
        raise ConfigurationError("Agentconf 数据库路径无效")
    database = (path.parent / Path(location).expanduser()).resolve() if location else None
    return AgentSettings(name, prompt, endpoint, database)


def resolve_endpoint(settings: AgentSettings) -> ResolvedModelEndpoint:
    """只读解析调用者已有的 Agentconf 端点。"""
    try:
        client = AgentsConfig(settings.agentconf_db_path, read_only=True)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise ConfigurationError("无法读取 Agentconf 用户库，请检查数据库路径和版本") from exc
    with client:
        try:
            endpoint = client.resolve_model_endpoint(settings.endpoint_name)
        except Exception as exc:
            raise ConfigurationError("Agentconf 模型端点无法解析，请检查端点名称和用户库") from exc
    if endpoint.model.model_type != "llm":
        raise ConfigurationError("所选 Agentconf 端点的用途必须为 llm")
    return endpoint
