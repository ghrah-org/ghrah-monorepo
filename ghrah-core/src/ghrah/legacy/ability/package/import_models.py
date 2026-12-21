"""为旧版 Operation 的声明式 Input 和 Output 生成索引。"""

import ast
from functools import reduce
from operator import or_
from typing import Annotated, Any, Literal, Optional

from ghrah.legacy.ability.package.errors import ManifestValidationError
from ghrah.legacy.ability.package.operation_schema import strip_schema_metadata
from pydantic import ConfigDict, Field, create_model

TYPES = {"bool": bool, "int": int, "float": float, "str": str, "Any": Any}
CONTAINERS = {"dict": dict, "list": list, "tuple": tuple, "set": set, "Optional": Optional}
FIELD_OPTIONS = {
    "title",
    "description",
    "alias",
    "examples",
    "ge",
    "gt",
    "le",
    "lt",
    "min_length",
    "max_length",
    "multiple_of",
    "pattern",
    "strict",
    "validation_alias",
    "serialization_alias",
}


def _require_index() -> ManifestValidationError:
    return ManifestValidationError(
        "复杂的 Input 或 Output 声明需要随 ZIP 提供生成后的 ability.yaml"
    )


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        if node.value.id in {"pydantic", "typing"}:
            return node.attr
    raise _require_index()


def _field(node: ast.Call):
    if _name(node.func) != "Field" or len(node.args) > 1:
        raise _require_index()
    options = {}
    for keyword in node.keywords:
        if keyword.arg == "default_factory" and isinstance(keyword.value, ast.Name):
            factory = {"list": list, "dict": dict, "set": set, "tuple": tuple}.get(keyword.value.id)
            if factory is None:
                raise _require_index()
            options[keyword.arg] = factory
        elif keyword.arg == "default" or keyword.arg in FIELD_OPTIONS:
            options[keyword.arg] = ast.literal_eval(keyword.value)
        else:
            raise _require_index()
    return Field(*(ast.literal_eval(arg) for arg in node.args), **options)


def _annotation(node: ast.expr):
    if isinstance(node, ast.Constant):
        if node.value is None:
            return type(None)
        if isinstance(node.value, str):
            return _annotation(ast.parse(node.value, mode="eval").body)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _annotation(node.left) | _annotation(node.right)
    if isinstance(node, ast.Subscript):
        name = _name(node.value)
        parts = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        if name == "Literal":
            return Literal[tuple(ast.literal_eval(part) for part in parts)]
        if name == "Annotated":
            if len(parts) != 2 or not isinstance(parts[1], ast.Call):
                raise _require_index()
            return Annotated[_annotation(parts[0]), _field(parts[1])]
        if name == "Union":
            return reduce(or_, (_annotation(part) for part in parts))
        if name in CONTAINERS:
            args = tuple(
                Ellipsis
                if isinstance(part, ast.Constant) and part.value is Ellipsis
                else _annotation(part)
                for part in parts
            )
            return CONTAINERS[name][args]
    if name := TYPES.get(_name(node)):
        return name
    raise _require_index()


def model_schema(model: ast.ClassDef) -> dict:
    """从声明式模型生成 schema，作者代码延后到工具实际调用。"""
    if len(model.bases) != 1 or _name(model.bases[0]) != "BaseModel" or model.keywords:
        raise _require_index()
    settings = {}
    fields = {}
    for node in model.body:
        if isinstance(node, ast.Assign):
            if not (
                len(node.targets) == 1
                and _name(node.targets[0]) == "model_config"
                and isinstance(node.value, ast.Call)
                and _name(node.value.func) == "ConfigDict"
                and not node.value.args
            ):
                raise _require_index()
            for item in node.value.keywords:
                if item.arg not in {"extra", "strict", "str_strip_whitespace"}:
                    raise _require_index()
                settings[item.arg] = ast.literal_eval(item.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.value is None:
                default = ...
            elif isinstance(node.value, ast.Call):
                default = _field(node.value)
            else:
                default = ast.literal_eval(node.value)
            fields[node.target.id] = (_annotation(node.annotation), default)
        elif not isinstance(node, (ast.Pass, ast.Expr)):
            raise _require_index()
    definitions = create_model(model.name, __config__=ConfigDict(**settings), **fields)
    return strip_schema_metadata(definitions.model_json_schema())
