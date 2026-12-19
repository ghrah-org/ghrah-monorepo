"""按已知存储格式解码配置。旧内核版本归一化只在读取时生效。"""

import json
import sqlite3

from pydantic import TypeAdapter

from ...entity.common import SubjectError
from ...entity.template_config import TEMPLATE_FORMAT, MemberSnapshot, TemplateDetail
from ...template_models import AgentTemplateConfig

COLUMNS = (
    "metadata",
    "model",
    "prompt",
    "context_policy",
    "available_members",
    "permission_request",
    "path_request",
)
_DETAIL = TypeAdapter(TemplateDetail)
_MEMBERS = TypeAdapter(MemberSnapshot)


def check_format(row: sqlite3.Row) -> None:
    """未知格式禁止按当前版本解释。"""
    if row["format"] != TEMPLATE_FORMAT:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板记录格式不受支持")


def decode_detail(row: sqlite3.Row) -> TemplateDetail:
    """使用原配置校验器解码七列，再冻结嵌套值。"""
    check_format(row)
    try:
        config = AgentTemplateConfig.model_validate(
            {key: json.loads(row[key]) for key in COLUMNS}
        ).document()
        for group, key in (("model", "model_overrides"), ("context_policy", "window")):
            if (value := config[group][key]) is not None:
                config[group][key] = {
                    "encoded": json.dumps(value, ensure_ascii=False, allow_nan=False)
                }
        data = {**dict(row), **config, "is_latest": bool(row["is_latest"])}
        return _DETAIL.validate_json(
            json.dumps(data, ensure_ascii=False, allow_nan=False), strict=True, extra="forbid"
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板配置无法解码") from exc


def decode_members(row: sqlite3.Row) -> MemberSnapshot:
    """仅校验成员列，不加载模型、提示词和策略。"""
    check_format(row)
    try:
        config = AgentTemplateConfig.model_validate(
            {
                "metadata": {"namespace": row["namespace"], "name": row["name"]},
                "available_members": json.loads(row["available_members"]),
            }
        )
        data = {
            "template_id": row["template_id"],
            "revision": row["revision"],
            "is_latest": bool(row["is_latest"]),
            "available_members": config.document()["available_members"],
        }
        return _MEMBERS.validate_json(json.dumps(data, ensure_ascii=False), strict=True)
    except (ValueError, TypeError) as exc:
        raise SubjectError("STORAGE_UNAVAILABLE", "模板成员无法解码") from exc
