"""授权技能的名称、内容地址与文本读取。"""

from pathlib import PurePosixPath

from ghrah_core.legacy.ability.package.definition import SkillDefinition
from ghrah_core.legacy.ability.package.paths import PathRuleError, check_relative_path
from ghrah_core.legacy.ability.package.sources import PackageVersion
from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.errors import CoreError


def names(row: PackageVersion, ref: ToolRef, skill: SkillDefinition) -> tuple[str, ...]:
    """生成旧版技能名、正文读地址及当前完整引用。"""
    alias = row.name or row.namespace
    prefix = f"{row.namespace}/{alias}/"
    if row.origin == "installed":
        prefix += f"{row.version}/"
    return (
        ref.member,
        f"{alias}/{ref.member}",
        f"{ref.package}.{ref.member}",
        prefix + skill.body.path,
    )


def read_skill(row: PackageVersion, ref: ToolRef, skill: SkillDefinition, path: str | None) -> dict:
    """从精确版本读取正文或声明的文本资源。"""
    if not row.available():
        raise CoreError("TOOL_UNAVAILABLE", "技能所属版本已撤回或摘要已改变")
    role, key = "skill", ref.member
    resource = skill.body
    relative = skill.body.path
    if path is not None:
        try:
            relative_path = check_relative_path(path, what="技能相对路径")
        except PathRuleError as exc:
            raise CoreError("ACCESS_DENIED", "技能相对路径无效") from exc
        joined = str(PurePosixPath(skill.body.path).parent / relative_path)
        candidates = {
            entry.path: (group, name, entry)
            for group, entries in (("asset", skill.assets), ("reference", skill.references))
            for name, entry in entries.items()
        }
        relative = relative_path if relative_path in candidates else joined
        if relative not in candidates:
            raise CoreError("ACCESS_DENIED", "此路径未声明为可读技能资源")
        role, key, resource = candidates[relative]
    if any(entry.path == relative for entry in skill.scripts.values()):
        raise CoreError("ACCESS_DENIED", "脚本资源使用独立执行许可")
    media = resource.media_type.split(";", 1)[0].strip().lower()
    if not (media.startswith("text/") or media in {"application/json", "application/yaml"}):
        raise CoreError("INVALID_ARGUMENT", "该技能资源不属于可载入的文本")
    try:
        content = row.read(relative)
        body = content.decode("utf-8")
        digest = row.files[check_relative_path(relative, what="技能资源")]
    except (OSError, ValueError) as exc:
        raise CoreError("TOOL_UNAVAILABLE", "当前技能资源不可读") from exc
    if len(content) > 28_000:
        raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "技能内容超过单次工具返回上限")
    alias = row.name or row.namespace
    member = f"skill/{ref.member}"
    if role != "skill":
        member += f"/{role}/{key}"
    return {
        "full_name": f"{alias}/{ref.member}",
        "instance_id": ref.package,
        "version_digest": row.digest,
        "member": member,
        "path": relative,
        "media_type": resource.media_type,
        "digest": digest,
        "total_bytes": len(content),
        "alias": alias,
        "uri": f"ability:{alias}/{member}",
        "content": body,
    }


def read_script_source(row: PackageVersion, skill: SkillDefinition, key: str) -> bytes:
    """仅从精确 Skill 的已声明脚本键取得经过摘要核验的源码。"""
    resource = skill.scripts.get(key)
    if resource is None:
        raise CoreError("ABILITY_DENIED", "Skill 未声明此脚本")
    script_root = PurePosixPath(skill.body.path).parent / "scripts"
    if not PurePosixPath(resource.path).is_relative_to(script_root):
        raise CoreError("ABILITY_DENIED", "脚本不在所属 Skill 的 scripts 目录中")
    if not row.available():
        raise CoreError("TOOL_UNAVAILABLE", "技能所属版本已撤回或摘要已改变")
    try:
        return row.read(resource.path)
    except (OSError, ValueError) as exc:
        raise CoreError("TOOL_UNAVAILABLE", "声明的脚本无法核验") from exc
