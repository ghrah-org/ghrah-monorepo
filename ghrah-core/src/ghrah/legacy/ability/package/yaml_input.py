# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""拒绝重复键的 Ability YAML 入口。"""

from typing import Any

import yaml
from ghrah.legacy.ability.package.errors import ManifestValidationError

try:  # libyaml 可用时用 C loader；不可用则退回纯 Python（慢 ~8 倍，但语义一致）
    from yaml import CSafeLoader as _SafeLoader
except ImportError:  # pragma: no cover - 取决于构建环境
    from yaml import SafeLoader as _SafeLoader


class _UniqueLoader(_SafeLoader):
    """定义与 frontmatter 均拒绝重复键与 ``<<`` merge key，避免后一项覆盖身份。"""

    def flatten_mapping(self, node: Any) -> None:
        """拒绝 merge key；锚点/别名仍可解析，生成物由生成器展开。"""
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ManifestValidationError("YAML merge key '<<' 不支持")
        super().flatten_mapping(node)


def _unique_mapping(loader: Any, node: Any, deep: bool = False) -> dict:
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ManifestValidationError(f"YAML 重复键: {key!r}")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueLoader.add_constructor("tag:yaml.org,2002:map", _unique_mapping)


def _reject_merge(loader: Any, node: Any) -> None:
    """拒绝 ``<<`` merge key；错误类型与重复键保持一致。"""
    raise ManifestValidationError("YAML merge key '<<' 不支持")


_UniqueLoader.add_constructor("tag:yaml.org,2002:merge", _reject_merge)


def load_yaml(raw: str) -> Any:
    """解析一段 YAML（定义面的**唯一**入口）。

    用在所有需要把定义面文本变成映射的地方（容器定义、正文 frontmatter）。
    注意 ``yaml.safe_load`` 恒为纯 Python 实现，与本机是否有 libyaml 无关；
    这里显式走 ``CSafeLoader``——36KB 定义从 ~75ms 降到 ~6ms，这是"每次查询
    都扫盘"能成立的前提。

    Args:
        raw: 待解析的 YAML 文本（UTF-8 已解码的字符串）。

    Returns:
        解析结果；标量/序列/映射都可能，调用方自行判型（定义面要求映射）。

    Raises:
        yaml.YAMLError: 文本不是合法 YAML。
    """
    return yaml.load(raw, Loader=_UniqueLoader)
