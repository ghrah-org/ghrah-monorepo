# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查特性归属守卫：实现必须在 Subject，Core 只保留通用能力。"""

from __future__ import annotations

import importlib.util

from ghrah.core.api.interfaces import CORE_CATALOG_INTERFACES, CORE_INTERFACES


def test_quality_capabilities_are_not_declared_in_core() -> None:
    for registry in (CORE_CATALOG_INTERFACES, CORE_INTERFACES):
        leaked = [name for name in registry.names() if name.startswith("abilities.quality_")]
        assert leaked == [], f"质量检查能力重新泄漏进 Core：{leaked}"


def test_quality_package_is_not_importable_from_core() -> None:
    assert importlib.util.find_spec("ghrah.quality") is None
