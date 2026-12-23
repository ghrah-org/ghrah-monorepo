"""旧动作仍由各模块提供，先检查来源和重复键再建立宿主索引。"""

from collections.abc import Callable, Iterable


def unique_handlers(*groups: tuple[str, Iterable[tuple[str, Callable]]]) -> dict[str, Callable]:
    """保留原始条目次序，拒绝组内与跨组同名覆盖。"""
    result = {}
    sources = {}
    for source, entries in groups:
        for name, handler in entries:
            if name in sources:
                raise ValueError(f"动作 {name} 重复注册于 {sources[name]} 和 {source}")
            sources[name] = source
            result[name] = handler
    return result
