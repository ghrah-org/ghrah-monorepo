# SPDX-License-Identifier: Apache-2.0
"""在生成 wheel 之前检查 Observer 声明、分派表与所选服务制品。"""

import sys
import tomllib
from pathlib import Path


def main() -> None:
    """按组件构建清单找到参与本次构建的服务定义。"""
    root = Path(__file__).resolve().parents[2]
    manifest = Path(__file__).parent / "components/ghrah-observer-backend.toml"
    build = tomllib.loads(manifest.read_text())
    component = root / build["tasks"]["wheel"]["cwd"]
    sys.path.insert(0, str(component / "src"))
    from ghrah_observer_backend.bootstrap.validation import declarations

    declarations(component / "component.toml", root / build["artifacts"]["definition"]["path"])


if __name__ == "__main__":
    main()
