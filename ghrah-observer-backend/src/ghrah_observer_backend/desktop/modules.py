# SPDX-License-Identifier: Apache-2.0
"""从发行组合投影的本地资源目录读取无服务的桌面应用。"""

import json
import re
from pathlib import Path


def modules(config: dict, assets: dict[str, Path]) -> dict[str, str]:
    """先核对整份声明，再与已有服务构件合并。能力授权仍由组合独立提供。"""
    roots = config.get("desktop_modules", {})
    if not isinstance(roots, dict):
        raise ValueError("桌面模块目录必须是映射")
    declarations = config.get("desktop_applications", {})
    if not isinstance(declarations, dict):
        raise ValueError("桌面应用声明必须是映射")
    specs, paths, entries = {}, {}, {}
    for key, source in roots.items():
        if (
            not isinstance(key, str)
            or not re.fullmatch("[a-z][a-z0-9-]*", key)
            or key in assets
            or key in declarations
            or not isinstance(source, str)
            or not Path(source).is_absolute()
        ):
            raise ValueError(f"无效或重复的桌面模块 {key}")
        path = Path(source)
        manifest = path / "application.json"
        if path.is_symlink() or manifest.is_symlink() or not manifest.is_file():
            raise ValueError(f"缺少本地桌面应用声明 {key}")
        spec = json.loads(manifest.read_bytes())
        if (
            not isinstance(spec, dict)
            or set(spec) != {"schema", "component", "module", "application"}
            or type(spec["schema"]) is not int
            or spec["schema"] != 1
            or spec["component"] != key
            or not isinstance(spec["module"], str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+\.js", spec["module"])
        ):
            raise ValueError(f"桌面模块描述无效 {key}")
        file = path / spec["module"]
        if file.is_symlink() or not file.is_file():
            raise ValueError(f"桌面模块入口无效 {key}")
        paths[key] = path
        entries[key] = spec["module"]
        specs[key] = spec["application"]
    assets.update(paths)
    config["desktop_applications"] = declarations | specs
    return entries
