# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""服务清单与监督器共享的命名绑定值。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceBinding:
    """显式指定挂载位置、解析 Scope 与资源所属命名空间。"""

    path: str
    scheme: str
    scope: str
    namespace: str
