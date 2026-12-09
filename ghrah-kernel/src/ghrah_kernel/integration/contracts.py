# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""当前系统服务的显式领域契约；不扩充内核基础入口。"""

NAMESPACE_SCHEMES = [
    {
        "name": "ns",
        "contract": "ghrah.namespace/v1",
        "actions": ["bind", "unbind", "inspect", "replace_bindings", "binding_result"],
    }
]
