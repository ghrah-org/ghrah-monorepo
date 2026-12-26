# SPDX-License-Identifier: Apache-2.0
"""只用已安装的后端与 Kernel 核对服务声明和运行依赖。"""

import sys
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path

from ghrah_observer_backend.bootstrap.lifecycle import run
from ghrah_observer_backend.bootstrap.validation import declarations
from ghrah_observer_backend.publication import publish_ui


def main(service: Path) -> None:
    """确认服务与发布接口可同时导入，不要求上层应用存在。"""
    backend = distribution("ghrah-observer-backend")
    assert backend.version == "0.1.0a0"
    assert set(backend.requires or []) == {"aiohttp==3.14.5", "ghrah-kernel==0.1.0a0"}
    assert any(".dist-info/licenses/" in str(p) for p in backend.files or [])
    bundled = Path(backend.locate_file("ghrah_observer_backend/observer.toml"))
    assert bundled.is_relative_to(sys.prefix) and bundled.read_bytes() == service.read_bytes()
    assert declarations() == declarations(service=service)
    assert callable(run) and callable(publish_ui)
    for key in ("ghrah", "ghrah_subject", "ghrah_service_manager", "ghrah_observer_client"):
        assert find_spec(key) is None, key


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("验收必须启用断言")
    main(Path(sys.argv[1]))
