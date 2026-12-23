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


def require_namespace_provider(configuration: dict) -> None:
    """启动预检和服务进程共同核对内置入口的服务类型。"""
    if configuration.get("provider") != "namespace":
        raise ValueError("ghrah_kernel.integration.entry 仅支持 namespace 服务")
