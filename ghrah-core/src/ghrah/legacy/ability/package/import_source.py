"""定位旧版 ZIP 里的包，收纳源码和裸 Skill。"""

import ast
import re
from pathlib import Path

import yaml
from ghrah.legacy.ability.package.definition import (
    AbilityDefinition,
    parse_definition,
)
from ghrah.legacy.ability.package.digest import file_digest
from ghrah.legacy.ability.package.errors import ManifestValidationError
from ghrah.legacy.ability.package.import_mcp import (
    McpDeclaration,
    read_mcp_declaration,
)
from ghrah.legacy.ability.package.import_models import model_schema
from ghrah.legacy.ability.package.operation_schema import strip_schema_metadata
from ghrah.legacy.ability.package.paths import derive_resource_key
from ghrah.legacy.ability.package.yaml_input import load_yaml

INDEX = "ability.yaml"
FORMAT = "ghrah.ability-definition"
ROLES = {
    "assets": "application/octet-stream",
    "references": "text/markdown",
    "scripts": "text/x-python",
}
ENCODED = {".py", ".md", ".yaml", ".yml", ".json"}


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")
    return slug if re.match(r"^[a-z]", slug) else "ability-" + slug


def _frontmatter(text: str) -> dict:
    header = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", text, re.DOTALL)
    parsed = load_yaml(header[1]) if header else None
    if not isinstance(parsed, dict):
        raise ManifestValidationError("Skill 缺少 YAML 头")
    return parsed


def _locate(root: Path) -> Path:
    # 保留归档顶层的 README 和其他包文件。
    if (root / INDEX).is_file() or any(
        (root / name).exists() for name in ("SKILL.md", "skills", "operations")
    ):
        return root
    roots = {path.parent for path in root.rglob(INDEX) if "__MACOSX" not in path.parts}
    if not roots:
        roots = {
            path.parent
            for name in ("skills", "operations")
            for path in root.rglob(name)
            if path.is_dir() and "__MACOSX" not in path.parts
        }
    if not roots:
        roots = {path.parent for path in root.rglob("SKILL.md") if "__MACOSX" not in path.parts}
    if len(roots) != 1:
        raise ManifestValidationError("压缩包应包含可唯一定位的一个能力包")
    return roots.pop()


def _normalize(root: Path) -> None:
    for path in root.rglob("*"):
        if path.suffix.lower() in ENCODED and path.is_file():
            raw = path.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf") or b"\r" in raw:
                path.write_bytes(
                    raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                )


def _skill(root: Path, body: Path) -> dict:
    header = _frontmatter(body.read_text(encoding="utf-8"))
    key = body.parent.name
    if header.get("name") != key:
        raise ManifestValidationError("Skill 名称与目录名不一致")
    description = header.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ManifestValidationError("Skill 缺少说明")
    entry = {
        "title": header.get("title", key),
        "description": description,
        "tags": header.get("tags", []),
        "body": {"path": body.relative_to(root).as_posix(), "media_type": "text/markdown"},
    }
    for role, default_type in ROLES.items():
        directory = body.parent / role
        resources = {}
        for path in sorted(file for file in directory.rglob("*") if file.is_file()):
            name = derive_resource_key(path.relative_to(directory).as_posix()).lower()
            if name in resources:
                raise ManifestValidationError("Skill 资源键重复")
            resources[name] = {
                "path": path.relative_to(root).as_posix(),
                "media_type": "text/plain"
                if path.suffix == ".txt"
                else ("text/markdown" if path.suffix == ".md" else default_type),
                "size": path.stat().st_size,
                "digest": file_digest(path),
            }
        if resources:
            entry[role] = resources
    return entry


def _source_operation(path: Path) -> dict:
    declarations = {}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    models = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    for node in tree.body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        for target in targets:
            if isinstance(target, ast.Name) and target.id in (
                "TITLE",
                "SUMMARY",
                "INPUT_SCHEMA",
                "OUTPUT_SCHEMA",
                "TAGS",
                "EFFECTS",
                "RESOURCES",
                "PERMISSIONS",
                "TIMEOUT_MS",
                "EXPOSE",
            ):
                declarations[target.id] = ast.literal_eval(node.value)
    for key, name in (("INPUT_SCHEMA", "Input"), ("OUTPUT_SCHEMA", "Output")):
        if key in declarations:
            declarations[key] = strip_schema_metadata(declarations[key])
        elif name in models:
            declarations[key] = model_schema(models[name])
        else:
            raise ManifestValidationError(f"{path.name} 缺少 {name} 模型和已生成的索引")
    return {
        "entry": f"operations/{path.name}",
        "title": declarations.get("TITLE", path.stem),
        "description": declarations.get("SUMMARY", path.stem),
        "input_schema": declarations["INPUT_SCHEMA"],
        "output_schema": declarations["OUTPUT_SCHEMA"],
        "tags": declarations.get("TAGS", []),
        "effects": declarations.get("EFFECTS", []),
        "resources": declarations.get("RESOURCES", {}),
        "permissions": declarations.get("PERMISSIONS", {}),
        "expose": declarations.get("EXPOSE", True),
        "execution": {
            "mode": "request",
            "timeout_ms": declarations.get("TIMEOUT_MS", 30000),
            "cancellation": "unsupported",
            "on_revoke": "drain",
            "retry": "never",
        },
    }


def prepare_source(
    unpacked: Path, filename: str
) -> tuple[Path, AbilityDefinition] | McpDeclaration:
    """读取已有定义，或为静态源码与裸 Skill 生成旧版索引。"""
    root = _locate(unpacked)
    _normalize(root)
    index = root / INDEX
    raw = index.read_text(encoding="utf-8") if index.is_file() else ""
    header = load_yaml(raw) if raw else {}
    if not isinstance(header, dict):
        raise ManifestValidationError("包定义不是对象")
    if header.get("origin") == "mcp":
        return read_mcp_declaration(root, header, filename)
    if "members" in header:
        return root, parse_definition(raw, source=filename)
    stem = re.sub(r"[-_]v?\d+\.\d+\.\d+$", "", Path(filename).stem)
    segments = [part for part in stem.split(".") if part][:2]
    namespace, *package_name = [_slug(part) for part in segments or ["package"]]
    title = (package_name[0] if package_name else namespace).replace("-", " ").title()
    identity = {"namespace": namespace, "version": "0.1.0"}
    if package_name:
        identity["name"] = package_name[0]
    bare = root / "SKILL.md"
    if bare.is_file():
        meta = _frontmatter(bare.read_text(encoding="utf-8"))
        key = meta.get("name", "")
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key):
            raise ManifestValidationError("Skill 名称无效")
        target = root / "skills" / key
        target.mkdir(parents=True)
        bare.rename(target / "SKILL.md")
        for role in ROLES:
            if (root / role).is_dir():
                (root / role).rename(target / role)
    skills = {
        path.parent.name: _skill(root, path) for path in sorted(root.glob("skills/*/SKILL.md"))
    }
    ops = {
        path.stem: _source_operation(path)
        for path in sorted(root.glob("operations/*.py"))
        if not path.name.startswith("_")
    }
    if not skills and not ops:
        raise ManifestValidationError("压缩包缺少 Skill 或 Operation")
    header.setdefault("identity", identity)
    header.setdefault("title", title)
    header.setdefault("description", f"{title}（上传导入时按目录内容生成）")
    header.update(format=FORMAT, schema_version="1", members={"operations": ops, "skills": skills})
    draft = parse_definition(yaml.safe_dump(header, allow_unicode=True), source=filename)
    header.update(schema_version="2", members=[member.to_wire() for member in draft.to_members()])
    rendered = yaml.safe_dump(header, allow_unicode=True, sort_keys=False)
    index.write_text(rendered, encoding="utf-8", newline="\n")
    return root, parse_definition(rendered, source=filename)
