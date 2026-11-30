# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查 HTTP 接口层：配置与 REST 路由。"""

from ghrah.subject.quality.config import QualityHttpConfig
from ghrah.subject.quality.router import create_router

__all__ = ["QualityHttpConfig", "create_router"]
