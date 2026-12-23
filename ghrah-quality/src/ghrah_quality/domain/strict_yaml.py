"""质检使用的严格 YAML 映射加载：拒绝重复键和非法结构。"""

from __future__ import annotations

import yaml


class _UniqueKeyLoader(yaml.SafeLoader):
    """拒绝重复映射键的 YAML 安全加载器。"""


def _construct_unique_mapping(
    loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[object, object]:
    loader.flatten_mapping(node)
    mapping: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise yaml.constructor.ConstructorError(
                None, None, "映射键必须可比较", key_node.start_mark
            ) from exc
        if duplicate:
            raise yaml.constructor.ConstructorError(
                None, None, f"重复的映射键 {key!r}", key_node.start_mark
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_mapping(text: str) -> dict[object, object] | None:
    """解析非空映射；任意 YAML 错误、重复键或非映射都返回 None。"""
    try:
        loaded = yaml.load(text, Loader=_UniqueKeyLoader)
    except yaml.YAMLError:
        return None
    return loaded if isinstance(loaded, dict) and loaded else None
