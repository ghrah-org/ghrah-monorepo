# SPDX-License-Identifier: Apache-2.0
"""旧发布方继续按原路径导入。保留顶层命名空间给可选的完整后端。"""

from ghrah_observer_client import publish_ui

__all__ = ["publish_ui"]
