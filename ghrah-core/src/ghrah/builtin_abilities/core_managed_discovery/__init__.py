"""包内置 ghrah.core 0.2.0 受管按需发现 Ability。"""

from ghrah.builtin_abilities.core_managed_discovery.discovery import Discovery
from ghrah.builtin_abilities.core_managed_discovery.operations import handlers

__all__ = ["Discovery", "handlers"]
