# SPDX-License-Identifier: Apache-2.0
"""随独立 wheel 携带与服务包同源的 Observer 定义。"""

import sys
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class ObserverBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        """安装态以服务管理器指定的同包定义为准。"""
        root = Path(self.root)
        definition = root / "observer.toml"
        if not definition.exists():
            # 旧组合配方只导出示例目录中的同版声明。
            definition = root.parent / "examples/subject-project-v2/services/observer.toml"
        sys.path.insert(0, str(root / "src"))
        try:
            from ghrah_observer_backend.bootstrap.validation import declarations

            declarations(service=definition)
        finally:
            sys.path.pop(0)
        build_data["force_include"][str(definition)] = "ghrah_observer_backend/observer.toml"
