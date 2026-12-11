# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""锚点补丁：路径校验、唯一锚点施加与拒绝留痕。

模型只提案 ``Patch``；锚点唯一性和文件边界由本模块负责，模型不能直接决定
任意路径写入。``synthesis`` 阶段只在内存在改文件，不落任务目录。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any

from ghrah.subject.evolution.core.domain.errors import PatchError
from ghrah.subject.evolution.core.domain.models import Patch
from ghrah.subject.evolution.core.domain.ports import ClusterJudge, PatchJudge, PatchReducer
from ghrah.subject.evolution.core.members.analysis import cluster_records

logger = logging.getLogger(__name__)

__all__ = [
    "apply_patch",
    "apply_patches",
    "load_member_files",
    "run_synthesis_stage",
]

_SAFE_CREATE_PREFIXES = ("references/",)


def _sanitize_clusters(
    raw_clusters: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    member_key: str,
) -> list[dict[str, Any]]:
    """过滤模型 cluster 中不存在的记录 id，并统一内部字段。"""
    valid_ids = {
        str(record.get("record_id")) for record in records if record.get("record_id") is not None
    }
    seen_ids: set[str] = set()
    seen_cluster_ids: set[str] = set()
    clusters: list[dict[str, Any]] = []
    for index, item in enumerate(raw_clusters):
        if not isinstance(item, Mapping):
            continue
        raw_ids = item.get("record_ids")
        if not isinstance(raw_ids, list):
            continue
        record_ids: list[str] = []
        for raw_id in raw_ids:
            record_id = str(raw_id)
            if record_id in valid_ids and record_id not in seen_ids:
                seen_ids.add(record_id)
                record_ids.append(record_id)
        if not record_ids:
            continue
        title = str(item.get("title") or item.get("label") or f"cluster {index + 1}")
        base_cluster_id = str(item.get("cluster_id") or f"cluster-{index + 1}")
        cluster_id = base_cluster_id
        suffix = 2
        while cluster_id in seen_cluster_ids:
            cluster_id = f"{base_cluster_id}-{suffix}"
            suffix += 1
        seen_cluster_ids.add(cluster_id)
        evidence_turns = item.get("evidence_turns")
        turns = (
            [int(turn) for turn in evidence_turns if isinstance(turn, int)]
            if isinstance(evidence_turns, list)
            else []
        )
        clusters.append(
            {
                "cluster_id": cluster_id,
                "member_key": member_key,
                "title": title,
                "mechanism": str(item.get("mechanism") or title),
                "count": len(record_ids),
                "record_ids": record_ids,
                "evidence_turns": turns,
                "representative": str(item.get("representative") or ""),
                "basis": str(item.get("basis") or "model"),
            }
        )
    return clusters


def _fill_uncovered_clusters(
    records: Sequence[Mapping[str, Any]],
    clusters: list[dict[str, Any]],
    member_key: str,
) -> list[dict[str, Any]]:
    """把模型漏掉的 records 用确定性 fallback 补成 cluster。"""
    covered = {str(record_id) for cluster in clusters for record_id in cluster["record_ids"]}
    uncovered = [record for record in records if str(record.get("record_id")) not in covered]
    if not uncovered:
        return clusters
    existing_ids = {str(cluster.get("cluster_id")) for cluster in clusters}
    for cluster in cluster_records(list(uncovered)):
        cluster_id = str(cluster.get("cluster_id"))
        suffix = 2
        while cluster_id in existing_ids:
            cluster_id = f"{cluster.get('cluster_id')}-{suffix}"
            suffix += 1
        existing_ids.add(cluster_id)
        cluster["cluster_id"] = cluster_id
        cluster["member_key"] = member_key
        cluster["basis"] = "fallback"
        clusters.append(cluster)
    return clusters


def _resolve_clusters(
    records: Sequence[Mapping[str, Any]],
    member_key: str,
    cluster_judge: ClusterJudge | None,
    *,
    task_id: str,
) -> list[dict[str, Any]]:
    """优先用 P8 聚类；模型不可用或输出为空时回退到确定性聚类。"""
    if not records:
        return []
    if cluster_judge is not None:
        try:
            raw_clusters = cluster_judge.cluster(member_key, records)
            clusters = _sanitize_clusters(raw_clusters, records, member_key)
            if clusters:
                return _fill_uncovered_clusters(records, clusters, member_key)
            logger.warning(
                "[evolution:%s] 成员 %s 的 P8 未返回可用聚类，回退到确定性聚类",
                task_id,
                member_key,
            )
        except Exception:
            logger.exception(
                "[evolution:%s] 成员 %s 的 P8 聚类失败，回退到确定性聚类",
                task_id,
                member_key,
            )
    return cluster_records(list(records))


def _normalize_path(file: str) -> str:
    path = PurePosixPath(file.replace("\\", "/"))
    if path.is_absolute() or not path.parts:
        raise PatchError(f"补丁路径非法: {file!r}")
    if any(part in {"..", ""} for part in path.parts):
        raise PatchError(f"补丁路径越界: {file!r}")
    return path.as_posix()


def _require_anchor(content: str, before: str | None) -> str:
    if not before:
        raise PatchError("替换/插入补丁缺少 before 锚点")
    count = content.count(before)
    if count != 1:
        raise PatchError(f"锚点必须唯一，当前出现 {count} 次")
    return before


def apply_patch(files: dict[str, str], patch: Patch) -> dict[str, str]:
    """在文件映射上施加一个补丁；失败抛 ``PatchError``。"""
    file = _normalize_path(patch.file)
    updated = dict(files)
    if patch.op == "create":
        if not file.startswith(_SAFE_CREATE_PREFIXES):
            raise PatchError(f"create 只允许写 references/ 下的文件: {file}")
        if file in updated:
            raise PatchError(f"create 目标已存在: {file}")
        updated[file] = patch.after
        return updated
    if file not in updated:
        raise PatchError(f"补丁目标不存在: {file}")
    content = updated[file]
    anchor = _require_anchor(content, patch.before)
    if patch.op == "replace":
        updated[file] = content.replace(anchor, patch.after, 1)
    elif patch.op == "insert_before":
        updated[file] = content.replace(anchor, patch.after + anchor, 1)
    elif patch.op == "insert_after":
        updated[file] = content.replace(anchor, anchor + patch.after, 1)
    else:
        raise PatchError(f"未知补丁操作: {patch.op}")
    return updated


def apply_patches(
    files: dict[str, str],
    patches: tuple[Patch, ...] | list[Patch],
) -> tuple[dict[str, str], list[Patch], list[dict[str, Any]]]:
    """顺序施加补丁；非法补丁进入 rejected，不影响其它补丁。"""
    updated = dict(files)
    applied: list[Patch] = []
    rejected: list[dict[str, Any]] = []
    for patch in patches:
        try:
            updated = apply_patch(updated, patch)
            applied.append(patch)
        except PatchError as exc:
            rejected.append({"patch": asdict(patch), "reason": str(exc)})
    return updated, applied, rejected


def load_member_files(root: str | Path) -> dict[str, str]:
    """读取成员目录下的 UTF-8 文本文件，路径统一为 ``/`` 分隔。

    技能包可能带 DXF/PNG 等二进制资产；补丁只能改文本，二进制文件不进入
    内存补丁集，最终临时包由版本器从基线完整复制后再施加文本更新。
    """
    base = Path(root)
    if not base.is_dir():
        raise PatchError(f"成员目录不存在: {base}")
    files: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(base).as_posix()
        data = path.read_bytes()
        if b"\x00" in data:
            continue
        try:
            files[relative] = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
    return files


def run_synthesis_stage(
    member_key: str,
    records: Sequence[Mapping[str, Any]],
    *,
    task_id: str,
    base_files: Mapping[str, str],
    member_text: str,
    judge: PatchJudge,
    cluster_judge: ClusterJudge | None = None,
    reducer: PatchReducer | None = None,
) -> dict[str, Any]:
    """对一个成员执行 P8 → P10/P11，并把结果压成阶段 payload。

    ``base_files`` 与 ``member_text`` 由调用方从基线成员目录读取；本函数只在内
    存中改文件，不写 ``records.json``、``patch/files`` 或 ``changes.json``。
    """
    record_items = [dict(record) for record in records]
    clusters = _resolve_clusters(
        record_items,
        member_key,
        cluster_judge,
        task_id=task_id,
    )
    by_id = {
        str(record.get("record_id")): record
        for record in record_items
        if record.get("record_id") is not None
    }
    logger.info(
        "[evolution:%s] 成员 %s P8 完成 记录数=%s 聚类数=%s",
        task_id,
        member_key,
        len(record_items),
        len(clusters),
    )
    proposals: list[Patch] = []
    applied: list[Patch] = []
    rejected: list[dict[str, Any]] = []
    if reducer is not None:
        for cluster in clusters:
            selected = [
                by_id[record_id]
                for record_id in cluster.get("record_ids", [])
                if record_id in by_id
            ]
            if selected:
                proposals.extend(judge.propose(member_key, member_text, selected, cluster=cluster))
        if proposals:
            proposals = list(reducer.reduce(member_key, proposals))
        updated, applied, rejected = apply_patches(dict(base_files), proposals)
        proposed = len(proposals)
    else:
        updated = dict(base_files)
        proposed = 0
        for cluster in clusters:
            selected = [
                by_id[record_id]
                for record_id in cluster.get("record_ids", [])
                if record_id in by_id
            ]
            if not selected:
                continue
            current_text = updated.get("SKILL.md", member_text)
            cluster_proposals = judge.propose(member_key, current_text, selected, cluster=cluster)
            proposed += len(cluster_proposals)
            updated, cluster_applied, cluster_rejected = apply_patches(updated, cluster_proposals)
            applied.extend(cluster_applied)
            rejected.extend(cluster_rejected)
    changed = {
        path: content for path, content in updated.items() if base_files.get(path) != content
    }
    removed = sorted(path for path in base_files if path not in updated)
    payload = {
        "member_key": member_key,
        "status": "succeeded" if applied else "no_patch",
        "error": None,
        "clusters": clusters,
        "proposed": proposed,
        "applied": [
            {"file": patch.file, "op": patch.op, "rationale": patch.rationale} for patch in applied
        ],
        "rejected": [
            {
                "patch": {
                    "file": str(item.get("patch", {}).get("file") or ""),
                    "op": str(item.get("patch", {}).get("op") or ""),
                },
                "reason": str(item.get("reason") or ""),
            }
            for item in rejected
        ],
        "patch_changes": len(applied),
        "changed_files": changed,
        "removed_files": removed,
    }
    logger.info(
        "[evolution:%s] 成员 %s P10 完成 提案数=%s 应用数=%s 拒绝数=%s",
        task_id,
        member_key,
        proposed,
        len(applied),
        len(rejected),
    )
    return payload
