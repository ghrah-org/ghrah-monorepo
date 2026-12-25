# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Evolution 服务配置、时间/游标/任务标识等无状态小工具。

``EvolutionService`` 通过 ``ghrah_evolution.service`` 重新导出这些符号，
保持原有模块级 monkeypatch 接缝与公开导入路径不变。
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_DEFAULT_MODEL = "deepseek-v4.1-flash-阿里云"
_STAGE_ORDER = ("ingest", "analysis", "synthesis", "aggregate", "evaluation")


@dataclass(frozen=True, slots=True)
class EvolutionConfig:
    """服务级配置；路径来自环境变量，便于本地起服务。"""

    root: Path
    default_model: str = _DEFAULT_MODEL
    projects_root: Path | None = None
    ability_roots: tuple[Path, ...] = ()
    install_root: Path | None = None
    mode: str = "ingest"
    api_token: str | None = None
    subject_db: Path | None = None
    gateway_db: Path | None = None
    model_chat_completions_url: str | None = None
    model_name: str | None = None
    model_api_key_env: str | None = None
    agentconf_db: Path | None = None
    interface_url: str | None = None

    @classmethod
    def from_env(cls) -> EvolutionConfig:
        import os

        root = Path(os.environ.get("GHRAH_EVOLUTION_ROOT", "~/.ghrah/evolution")).expanduser()
        model = os.environ.get("GHRAH_EVOLUTION_MODEL_ENDPOINT", _DEFAULT_MODEL)
        mode = os.environ.get("GHRAH_EVOLUTION_MODE", "ingest")
        api_token = os.environ.get("GHRAH_EVOLUTION_API_TOKEN") or None
        projects_root = Path(
            os.environ.get("GHRAH_EVOLUTION_PROJECTS_ROOT", "~/.ghrah/workbench/data/projects")
        ).expanduser()
        raw_roots = os.environ.get("GHRAH_EVOLUTION_ABILITY_ROOTS", "~/.ghrah/workbench/ability")
        install_root = Path(
            os.environ.get("GHRAH_EVOLUTION_INSTALL_ROOT", "~/.ghrah/workbench/ability")
        ).expanduser()
        ability_roots = tuple(
            Path(part).expanduser().resolve()
            for part in raw_roots.split(os.pathsep)
            if part.strip()
        )
        raw_subject_db = os.environ.get(
            "GHRAH_EVOLUTION_SUBJECT_DB", "~/.ghrah/workbench/data/subject.db"
        )
        return cls(
            root=root.resolve(),
            default_model=model,
            projects_root=projects_root.resolve(),
            ability_roots=ability_roots,
            install_root=install_root.resolve(),
            mode=mode,
            api_token=api_token,
            subject_db=Path(raw_subject_db).expanduser().resolve(),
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
            interface_url=os.environ.get("GHRAH_EVOLUTION_INTERFACE_URL") or None,
        )

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> EvolutionConfig:
        """从内核下发的配置构造；缺省项与 :meth:`from_env` 保持一致。"""
        import os

        base = cls.from_env()

        def path_of(key: str, fallback: Path | None) -> Path | None:
            value = raw.get(key)
            if value in (None, ""):
                return fallback
            return Path(str(value)).expanduser().resolve()

        roots = raw.get("ability_roots")
        if isinstance(roots, str):
            parts: list[str] = roots.split(os.pathsep)
        elif isinstance(roots, (list, tuple)):
            parts = [str(item) for item in roots]
        else:
            parts = []
        ability_roots = tuple(Path(part).expanduser().resolve() for part in parts if part.strip())
        return cls(
            root=path_of("root", base.root) or base.root,
            default_model=str(raw.get("default_model") or base.default_model),
            projects_root=path_of("projects_root", base.projects_root),
            ability_roots=ability_roots or base.ability_roots,
            install_root=path_of("install_root", base.install_root),
            mode=str(raw.get("mode") or base.mode),
            api_token=raw.get("api_token") or None,
            subject_db=path_of("subject_db", base.subject_db),
            gateway_db=path_of("gateway_db", base.gateway_db),
            model_chat_completions_url=raw.get("model_chat_completions_url")
            or base.model_chat_completions_url,
            model_name=raw.get("model_name") or base.model_name,
            model_api_key_env=raw.get("model_api_key_env") or base.model_api_key_env,
            agentconf_db=path_of("agentconf_db", base.agentconf_db),
            interface_url=str(raw["interface_url"])
            if raw.get("interface_url")
            else base.interface_url,
        )


def _optional_path(value: str | None) -> Path | None:
    """把可选环境变量读成绝对路径；空值表示交给调用方决定默认位置。"""
    text = (value or "").strip()
    return Path(text).expanduser().resolve() if text else None


def _ensure_within(path: Path, roots: tuple[Path, ...], label: str) -> None:
    if not roots:
        return
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in roots):
        raise ValueError(f"{label} 不在允许的根目录内: {path}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _duration_ms(started_at: str | None, finished_at: str | None) -> int | None:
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


def _encode_cursor(created_at: str, task_id: str) -> str:
    raw = json.dumps([created_at, task_id], ensure_ascii=False, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str) -> tuple[str, str]:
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


def _safe_task_id(value: str | None) -> str:
    if value is None:
        return "evo-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    text = value.strip()
    if not text or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in text):
        raise ValueError("task_id 只允许小写字母、数字、-、_")
    return text
