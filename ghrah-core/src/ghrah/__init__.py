"""旧 ``ghrah.*`` 导入路径的兼容垫片。

实现已并入 :mod:`ghrah_core.legacy`；本包把旧模块名别名到同一批规范模块对象，
让尚未迁完的下游包继续使用旧导入路径，不产生重复的类身份。
"""

from __future__ import annotations

import sys
from importlib import import_module
from pathlib import Path

import ghrah_core.legacy as _legacy

_root = Path(_legacy.__file__).parent
_names: set[str] = set()
for _path in _root.rglob("*.py"):
    _relative = _path.relative_to(_root)
    if "__pycache__" in _relative.parts or "packages" in _relative.parts:
        continue
    _parts = list(_relative.with_suffix("").parts)
    if _parts[-1] == "__init__":
        _parts.pop()
    for _index in range(1, len(_parts) + 1):
        _names.add(".".join(_parts[:_index]))

for _name in sorted(_names, key=lambda value: (value.count("."), value)):
    _module = import_module(f"{_legacy.__name__}.{_name}")
    _old_name = f"{__name__}.{_name}"
    sys.modules[_old_name] = _module
    if "." not in _name:
        globals()[_name] = _module

del _root, _names, _path, _relative, _parts, _index, _name, _module, _old_name
