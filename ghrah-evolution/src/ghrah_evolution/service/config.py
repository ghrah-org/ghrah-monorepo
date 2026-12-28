# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 服务配置与时间/游标/任务标识等无状态工具。"""

from __future__ import annotations

import base64
import binascii
import json
import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "EvolutionConfig",
    "decode_cursor",
    "duration_ms",
    "encode_cursor",
    "ensure_within",
    "now_iso",
    "safe_task_id",
]

_DEFAULT_MODEL = "deepseek-v4.1-flash-阿里云"


@dataclass(frozen=True, slots=True)
class EvolutionConfig:
    """服务级配置；路径来自环境变量或内核下发的配置映射。"""

    root: Path
    default_model: str = _DEFAULT_MODEL
    projects_root: Path | None = None
    install_root: Path | None = None
    mode: str = "ingest"
    api_token: str | None = None
    gateway_db: Path | None = None
    model_chat_completions_url: str | None = None
    model_name: str | None = None
    model_api_key_env: str | None = None
    agentconf_db: Path | None = None

    @classmethod
    def from_env(cls) -> EvolutionConfig:
        """从环境变量读取独立/内嵌两种部署共用的配置。"""
        root = Path(os.environ.get("GHRAH_EVOLUTION_ROOT", "~/.ghrah/evolution")).expanduser()
        model = os.environ.get("GHRAH_EVOLUTION_MODEL_ENDPOINT", _DEFAULT_MODEL)
        mode = os.environ.get("GHRAH_EVOLUTION_MODE", "ingest")
        api_token = os.environ.get("GHRAH_EVOLUTION_API_TOKEN") or None
        projects_root = Path(
            os.environ.get("GHRAH_EVOLUTION_PROJECTS_ROOT", "~/.ghrah/workbench/data/projects")
        ).expanduser()
        install_root = Path(
            os.environ.get("GHRAH_EVOLUTION_INSTALL_ROOT", "~/.ghrah/workbench/ability")
        ).expanduser()
        return cls(
            root=root.resolve(),
            default_model=model,
            projects_root=projects_root.resolve(),
            install_root=install_root.resolve(),
            mode=mode,
            api_token=api_token,
            gateway_db=Path(
                os.environ.get("GHRAH_EVOLUTION_GATEWAY_DB", str(root / "gateway.sqlite3"))
            )
            .expanduser()
            .resolve(),
            model_chat_completions_url=(
                os.environ.get("GHRAH_EVOLUTION_MODEL_CHAT_COMPLETIONS_URL")
                or os.environ.get("GHRAH_MODEL_CHAT_COMPLETIONS_URL")
                or None
            ),
            model_name=(
                os.environ.get("GHRAH_EVOLUTION_MODEL_NAME")
                or os.environ.get("GHRAH_MODEL_NAME")
                or None
            ),
            model_api_key_env=(
                os.environ.get("GHRAH_EVOLUTION_MODEL_API_KEY_ENV")
                or os.environ.get("GHRAH_MODEL_API_KEY_ENV")
                or None
            ),
            agentconf_db=_optional_path(os.environ.get("GHRAH_EVOLUTION_AGENTCONF_DB")),
        )

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> EvolutionConfig:
        """从内核下发的配置构造；缺省项与 :meth:`from_env` 保持一致。"""
        base = cls.from_env()

        def path_of(key: str, fallback: Path | None) -> Path | None:
            value = raw.get(key)
            if value in (None, ""):
                return fallback
            return Path(str(value)).expanduser().resolve()

        return cls(
            root=path_of("root", base.root) or base.root,
            default_model=str(raw.get("default_model") or base.default_model),
            projects_root=path_of("projects_root", base.projects_root),
            install_root=path_of("install_root", base.install_root),
            mode=str(raw.get("mode") or base.mode),
            api_token=raw.get("api_token") or None,
            gateway_db=path_of("gateway_db", base.gateway_db),
            model_chat_completions_url=raw.get("model_chat_completions_url")
            or base.model_chat_completions_url,
            model_name=raw.get("model_name") or base.model_name,
            model_api_key_env=raw.get("model_api_key_env") or base.model_api_key_env,
            agentconf_db=path_of("agentconf_db", base.agentconf_db),
        )


def _optional_path(value: str | None) -> Path | None:
    """把可选环境变量读成绝对路径；空值表示交给调用方决定默认位置。"""
    text = (value or "").strip()
    return Path(text).expanduser().resolve() if text else None


def ensure_within(path: Path, roots: tuple[Path, ...], label: str) -> None:
    """校验路径落在允许的根目录内；没有配置根目录时不做限制。"""
    if not roots:
        return
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in roots):
        raise ValueError(f"{label} 不在允许的根目录内: {path}")


def now_iso() -> str:
    """当前 UTC 时间的 ISO 字符串。"""
    return datetime.now(UTC).isoformat()


def duration_ms(started_at: str | None, finished_at: str | None) -> int | None:
    """由任务时间戳派生毫秒时长；缺失或非法时返回 None。"""
    if not started_at or not finished_at:
        return None
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return max(0, int((end - start).total_seconds() * 1000))


def encode_cursor(created_at: str, task_id: str) -> str:
    """把摘要列表的游标编码为 base64url JSON。"""
    raw = json.dumps([created_at, task_id], ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(value: str) -> tuple[str, str]:
    """解码摘要列表游标；非法输入抛 ValueError。"""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        payload = json.loads(raw)
    except (binascii.Error, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("cursor 非法") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != 2
        or not all(isinstance(item, str) and item for item in payload)
    ):
        raise ValueError("cursor 非法")
    return payload[0], payload[1]


def safe_task_id(value: str | None) -> str:
    """生成或校验任务标识；只允许小写字母、数字、连字符与下划线。"""
    if value is None:
        return "evo-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    text = value.strip()
    if not text or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in text):
        raise ValueError("task_id 只允许小写字母、数字、-、_")
    return text
