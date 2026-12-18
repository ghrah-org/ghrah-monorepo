"""组合根：解析发行版配置、装配端口适配器、构造服务与协议宿主。"""

from .composition import build_dispatcher
from .provider_host import CoreProviderHost
from .validation import core_manifest_path, load_manifest, validate_contract

__all__ = [
    "CoreProviderHost",
    "build_dispatcher",
    "core_manifest_path",
    "load_manifest",
    "validate_contract",
]
