# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""权限管理只读查询。"""

from ghrah.protocol.ability_tree import EmptyTreeRequest
from ghrah.protocol.permission_control import PermissionPresetsView

from ghrah.ability.permissions.authority.presets import permission_presets


async def presets(_: EmptyTreeRequest) -> PermissionPresetsView:
    """返回 Core 定义的基本档位。"""
    return permission_presets()
