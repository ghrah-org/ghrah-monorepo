# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""锚点补丁：路径校验、唯一锚点施加与拒绝留痕。

模型只提案 ``Patch``；落盘、锚点唯一性和文件边界由本模块负责，模型不能直接
决定任意路径写入。
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any

from ghrah.subject.evolution.core.domain.errors import PatchError, TaskStateError
from ghrah.subject.evolution.core.domain.layout import TaskLayout
from ghrah.subject.evolution.core.domain.models import Patch
from ghrah.subject.evolution.core.domain.ports import PatchJudge
from ghrah.subject.evolution.core.tasks.store import TaskStore

logger = logging.getLogger(__name__)

__all__ = [
    "apply_patch",
    "apply_patches",
    "load_member_files",
    "materialize_files",
    "run_member_synthesis",
    "synthesize_member",
    "write_synthesis",
]

_SAFE_CREATE_PREFIXES = ("references/",)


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
    内存补丁集，候选版本由版本器从基线完整复制后再施加文本更新。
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


def materialize_files(root: str | Path, files: dict[str, str]) -> None:
    """把文件映射写到目录；调用方应先复制基线到临时目录。"""
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        path = base / _normalize_path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")


def synthesize_member(
    member_key: str,
    member_text: str,
    records: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    judge: PatchJudge,
    *,
    base_files: dict[str, str] | None = None,
) -> dict[str, Any]:
    """调用补丁端口并在内存中施加；返回提案/接受/拒绝与最终文件。"""
    files = dict(base_files or {})
    proposals = judge.propose(member_key, member_text, records)
    updated, applied, rejected = apply_patches(files, proposals)
    return {
        "member_key": member_key,
        "files": updated,
        "proposed": len(proposals),
        "applied": applied,
        "rejected": rejected,
        "patch_changes": len(applied),
    }


def write_synthesis(path: str | Path, result: dict[str, Any]) -> None:
    """把补丁结果写成 JSON；文件内容不写入该报告。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "member_key": result["member_key"],
        "proposed": result["proposed"],
        "applied": [asdict(patch) for patch in result["applied"]],
        "rejected": result["rejected"],
        "patch_changes": result["patch_changes"],
    }
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )


def run_member_synthesis(
    task_id: str,
    *,
    root: str | Path,
    member_key: str,
    judge: PatchJudge,
) -> dict[str, Any]:
    """读取成员记录集，调用补丁端口并把候选文件写到 ``members/<key>/patch``。"""
    layout = TaskLayout(Path(root) / task_id)
    snapshot = json.loads(layout.task_json.read_text(encoding="utf-8"))
    ability = snapshot["ability"]
    with TaskStore(layout.task_db) as store:
        subtask = store.get_subtask(task_id, member_key)
        if subtask.status != "succeeded":
            raise TaskStateError(f"子任务尚未成功，不能合成补丁: {subtask.status}")
    member_dir = layout.member_dir(member_key)
    records_payload = json.loads((member_dir / "records.json").read_text(encoding="utf-8"))
    records = records_payload.get("records", [])
    base_skill = Path(str(ability["package_root"])) / "skills" / member_key
    base_files = load_member_files(base_skill) if base_skill.is_dir() else {}
    skill_file = base_skill / "SKILL.md"
    member_text = skill_file.read_text(encoding="utf-8") if skill_file.is_file() else ""
    logger.info(
        "[evolution:%s] member %s P10 start records=%s",
        task_id,
        member_key,
        len(records),
    )
    result = synthesize_member(
        member_key,
        member_text,
        records,
        judge,
        base_files=base_files,
    )
    logger.info(
        "[evolution:%s] member %s P10 done proposed=%s applied=%s rejected=%s",
        task_id,
        member_key,
        result["proposed"],
        len(result["applied"]),
        len(result["rejected"]),
    )
    patch_dir = member_dir / "patch" / "files"
    if patch_dir.exists():
        shutil.rmtree(patch_dir)
    materialize_files(patch_dir, result["files"])
    write_synthesis(member_dir / "patch" / "changes.json", result)
    outcome_path = member_dir / "outcome.json"
    outcome = json.loads(outcome_path.read_text(encoding="utf-8")) if outcome_path.is_file() else {}
    outcome["patch_changes"] = result["patch_changes"]
    outcome["status"] = "no_patch" if result["patch_changes"] == 0 else "succeeded"
    outcome_path.write_text(
        json.dumps(outcome, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    return result
