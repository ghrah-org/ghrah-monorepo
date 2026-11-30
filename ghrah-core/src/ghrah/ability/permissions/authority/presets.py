# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""Core 提供的基础审批策略。"""

from ghrah.protocol.permission_control import (
    PermissionMode,
    PermissionPolicy,
    PermissionPresetsView,
    PermissionPresetView,
)


def permission_presets() -> PermissionPresetsView:
    """返回三个可由管理端选用的策略文档。"""
    return PermissionPresetsView(
        presets=[
            PermissionPresetView(id="standard", policy=PermissionPolicy()),
            PermissionPresetView(
                id="read_only", policy=PermissionPolicy(mode=PermissionMode.READ_ONLY)
            ),
            PermissionPresetView(
                id="full_access", policy=PermissionPolicy(mode=PermissionMode.FULL_ACCESS)
            ),
        ]
    )
