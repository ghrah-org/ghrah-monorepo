# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""轨迹重建：把一个 session 分支重建为一条会话轨迹。

只做重建与事实归集，不派生 outcome、不调用模型、不做目标识别。消息顺序、
turn 编号与工具结果配对在此一次产生，后续阶段只读。

会话库的真实形状：
- ``nodes`` 一行是一次 LLM 迭代，``iteration`` 是链深度，不是 turn；
- 根节点 ``messages_snapshot`` 只有 system 消息；
- ``messages_delta`` 的元素是 ``{role, content_blocks[], metadata}``；
- ``tool_result.content`` 是 Python repr，不是 JSON；
- ``action_results`` 与同一节点的工具调用按顺序对应，没有 tool_call_id。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from ghrah_evolution.core.domain.errors import PackageWriteError, TrajectoryError
from ghrah_evolution.core.domain.ids import trajectory_id
from ghrah_evolution.core.domain.models import (
    AbilityUse,
    MemberUse,
    SessionRef,
    SessionTrajectory,
)
from ghrah_evolution.core.source.sqlite import SqliteSessionSource
from ghrah_evolution.core.source.trajectory_builder import (
    _blocks,
    _Builder,
    _json_list,
    _json_object,
    _plain_content,
    _text_blocks,
)
from ghrah_evolution.core.source.trajectory_package import (
    _line,
    _meta,
    _write_json,
    _write_jsonl,
)

__all__ = ["normalize_session", "write_trajectory_package"]

_FRAMEWORK_TOOLS = frozenset({"init", "conversation"})
_MAX_SUMMARY = 120


def _root_snapshot(nodes: tuple[Any, ...]) -> Any | None:
    for node in nodes:
        if bool(node["is_snapshot"]) and node["parent_id"] is None:
            return node
    for node in nodes:
        if bool(node["is_snapshot"]):
            return node
    return None


def _node_timestamp(node: Any) -> str | None:
    value = node["timestamp"]
    return str(value) if value is not None else None


def _terminated_by(deliveries: tuple[dict[str, Any], ...]) -> str:
    requests = [row for row in deliveries if row.get("consumed_node_id") is not None]
    if not requests:
        return "unknown"
    states = {str(row.get("state") or "") for row in requests}
    if any(state in {"failed", "interrupted"} for state in states):
        return "error"
    if any(row.get("error") for row in requests):
        return "error"
    if states == {"completed"}:
        return "user_end"
    return "unknown"


def _abilities(
    builder: _Builder,
    bindings: dict[str, Any],
    ability_catalog: dict[str, dict[str, Any]],
) -> tuple[AbilityUse, ...]:
    groups: dict[str, dict[str, Any]] = {}
    for name in sorted(builder.called):
        if name in _FRAMEWORK_TOOLS:
            continue
        binding = bindings.get(name)
        if binding is None:
            full_name = "unattributed"
            member_key = name
            member_type = "unknown"
            version = None
            digest = None
        else:
            full_name = binding.full_name or binding.alias or "unattributed"
            member_key = binding.member
            member_type = binding.member_type
            version = binding.version
            digest = binding.version_digest
        group = groups.setdefault(
            full_name,
            {"version": version, "digest": digest, "members": {}},
        )
        if group["version"] is None:
            group["version"] = version
        if group["digest"] is None:
            group["digest"] = digest
        group["members"][member_key] = MemberUse(
            key=member_key,
            type=member_type,
            called=builder.called.get(name, 0),
            failed=builder.failed.get(name, 0),
        )
    for alias, loaded in builder.loaded_skills.items():
        identity = ability_catalog.get(alias, {})
        full_name = str(identity.get("full_name") or "unattributed")
        group = groups.setdefault(
            full_name,
            {
                "version": identity.get("version"),
                "digest": identity.get("version_digest"),
                "members": {},
            },
        )
        if group["version"] is None:
            group["version"] = identity.get("version")
        if group["digest"] is None:
            group["digest"] = identity.get("version_digest")
        for key, turn in loaded.items():
            existing = group["members"].get(key)
            if existing is None:
                group["members"][key] = MemberUse(
                    key=key,
                    type="skill",
                    loaded_turns=(turn,),
                )
            else:
                group["members"][key] = MemberUse(
                    key=key,
                    type="skill",
                    loaded_turns=tuple(sorted({*existing.loaded_turns, turn})),
                    references_read=existing.references_read,
                    called=existing.called,
                    failed=existing.failed,
                )
    return tuple(
        AbilityUse(
            full_name=full_name,
            version=group["version"],
            version_digest=group["digest"],
            members=tuple(group["members"][key] for key in sorted(group["members"])),
        )
        for full_name, group in sorted(groups.items())
    )


def _task_summary(builder: _Builder, session: SessionRef) -> str:
    for line in builder.lines:
        if line.role == "user" and line.content.strip():
            text = " ".join(line.content.split())
            return text[:_MAX_SUMMARY]
    name = session.name.strip() if session.name else ""
    return name[:_MAX_SUMMARY] or session.session_id


def normalize_session(
    source: SqliteSessionSource,
    session_id: str,
    *,
    branch_id: str | None = None,
) -> SessionTrajectory:
    """把一个 session 分支重建为一条会话轨迹。

    Args:
        source: 已打开、只读的会话源。
        session_id: 会话标识。
        branch_id: 可选分支；缺省取 active_branch_id，再缺省取第一个。

    Returns:
        ``SessionTrajectory``；``transcript`` 与 ``segments`` 已按整条会话编号。

    Raises:
        SessionNotFound: 会话不存在。
        BranchNotFound: 指定分支不存在。
        TrajectoryError: 节点为空，或消息结构无法解析。
    """
    session = source.get_session(session_id)
    branch = source.choose_branch(session, branch_id)
    nodes = source.nodes(session_id, branch.branch_id)
    if not nodes:
        raise TrajectoryError(f"会话 {session_id} 分支 {branch.branch_id} 没有节点")

    builder = _Builder()
    root = _root_snapshot(nodes)
    has_system = False
    if root is not None:
        for message in _json_list(root["messages_snapshot"]):
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "system":
                builder.append_system(_text_blocks(_blocks(message)) or _plain_content(message))
                has_system = True
            elif role == "user":
                builder.append_user(message)
            elif role == "ai":
                builder.append_ai(message)
            elif role == "tool":
                builder.append_tool(message, [])
    if not has_system and session.system_prompt:
        builder.append_system(session.system_prompt)
        has_system = True

    for node in nodes:
        if root is not None and node["id"] == root["id"]:
            continue
        builder.see_node_metadata(_json_object(node["metadata"]))
        builder.begin_node()
        action_results = _json_list(node["action_results"])
        for message in _json_list(node["messages_delta"]):
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "system":
                builder.append_system(_text_blocks(_blocks(message)) or _plain_content(message))
            elif role == "user":
                builder.append_user(message)
            elif role == "ai":
                builder.append_ai(message)
            elif role == "tool":
                builder.append_tool(message, action_results)
    builder.finish()

    started_at = _node_timestamp(nodes[0]) or session.created_at
    ended_at = _node_timestamp(nodes[-1])
    bindings = source.tool_bindings()
    abilities = _abilities(builder, bindings, source.ability_catalog())
    return SessionTrajectory(
        traj_id=trajectory_id(session.session_id, branch.branch_id, started_at),
        session_id=session.session_id,
        branch_id=branch.branch_id,
        started_at=started_at,
        ended_at=ended_at,
        turn_count=builder.turn_count(),
        model=builder.model,
        terminated_by=_terminated_by(source.deliveries(session_id)),
        task_summary=_task_summary(builder, session),
        transcript=tuple(builder.lines),
        segments=builder.segments_value(),
        abilities=abilities,
        surface_source="registry_current" if bindings else "heuristic",
        surface_confidence="medium" if any(item.version_digest for item in abilities) else "low",
        signals={
            "downstream_ok": None,
            "explicit_positive": False,
            "explicit_negative": False,
            "rework_count": 0,
            "tool_error_count": builder.tool_error_count,
            "adopted_hint": None,
        },
        replayable=False,
        multi_task=False,
    )


def write_trajectory_package(
    trajectory: SessionTrajectory,
    output_root: str | Path,
) -> Path:
    """把一条会话轨迹写到 ``output_root/<traj_id>/``。

    Args:
        trajectory: 轨迹重建产出的轨迹。
        output_root: 轨迹根目录，不存在时创建。

    Returns:
        目标目录。

    Raises:
        PackageWriteError: 目标已存在、写入失败或内容无法序列化。
    """
    root = Path(output_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = root / trajectory.traj_id
    if target.exists():
        raise PackageWriteError(f"轨迹目录已存在: {target}")

    temp = Path(tempfile.mkdtemp(prefix=f".{trajectory.traj_id}.", dir=root))
    try:
        _write_json(temp / "meta.json", _meta(trajectory))
        _write_jsonl(temp / "transcript.jsonl", [_line(line) for line in trajectory.transcript])
        (temp / "artifacts").mkdir()
        (temp / "input_snapshot").mkdir()
        os.replace(temp, target)
    except (OSError, TypeError, ValueError) as exc:
        shutil.rmtree(temp, ignore_errors=True)
        raise PackageWriteError(f"写出轨迹包失败: {target}") from exc
    return target
