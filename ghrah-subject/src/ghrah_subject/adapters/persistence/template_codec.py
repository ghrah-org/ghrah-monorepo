"""当前存储格式的七组配置和独立创建回执。"""

import json
import sqlite3
from dataclasses import replace

from ...entity.common import SubjectError
from ...entity.template_config import TEMPLATE_FORMAT, CreateConfig, MemberSnapshot, TemplateDetail
from ...serialization import encode, strict_decode, template_values
from ...service.templates import rules

COLUMNS = (
    "metadata",
    "model",
    "prompt",
    "context_policy",
    "available_members",
    "permission_request",
    "path_request",
)


def check_format(row: sqlite3.Row) -> None:
    """未知格式禁止按当前版本解释。"""
    if row["format"] != TEMPLATE_FORMAT:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板记录格式不受支持")


def encode_columns(detail: TemplateDetail) -> tuple[str, ...]:
    """只写入现有七列，并沿用原来的 JSON 编码。"""
    document = encode(detail)
    return tuple(
        json.dumps(
            document[key],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        for key in COLUMNS
    )


def decode_receipt(value: dict) -> TemplateDetail:
    """首次回执独立于当前行，不能重新排序、重算计数或覆盖归档时间。"""
    try:
        receipt = strict_decode(TemplateDetail, template_values(value))
        if receipt.format != TEMPLATE_FORMAT:
            raise ValueError("未知回执格式")
        return receipt
    except ValueError as exc:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板创建回执无法解码") from exc


def decode_detail(row: sqlite3.Row) -> TemplateDetail:
    """读历史配置时兼容旧内核成员和旧缺省值，不写回原列。"""
    check_format(row)
    try:
        config = strict_decode(
            CreateConfig, template_values({key: json.loads(row[key]) for key in COLUMNS})
        )
        detail = rules.initial(rules.normalize(config), row["template_id"], row["created_at"])
        return replace(
            detail,
            revision=row["revision"],
            is_latest=bool(row["is_latest"]),
            reference_count=row["reference_count"],
            updated_at=row["updated_at"],
            archived_at=row["archived_at"],
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板配置无法解码") from exc


def decode_members(row: sqlite3.Row) -> MemberSnapshot:
    """仅校验成员列，不加载模型、提示词和策略。"""
    check_format(row)
    try:
        snapshot = strict_decode(
            MemberSnapshot,
            template_values(
                {
                    "template_id": row["template_id"],
                    "revision": row["revision"],
                    "is_latest": bool(row["is_latest"]),
                    "available_members": json.loads(row["available_members"]),
                }
            ),
        )
        return replace(
            snapshot,
            available_members=rules.sorted_members(rules.members(snapshot.available_members)),
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板成员无法解码") from exc
