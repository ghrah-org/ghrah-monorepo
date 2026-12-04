# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""引擎实现。

- :mod:`.agent` —— 真实引擎：一次受预算约束的只读探索 + 结构化提交；
- :mod:`.fake` —— 确定性引擎：测试与 CI 用，不触碰模型；
- :mod:`.tools` —— 限定在包根内的只读工具面；
- :mod:`.prompt` —— rubric 与提交契约。
"""

from __future__ import annotations

from ghrah.subject.quality.engine.agent import AgentCheckEngine
from ghrah.subject.quality.engine.base import CheckEngine, EngineEvent, EngineOutcome
from ghrah.subject.quality.engine.fake import FakeEngine
from ghrah.subject.quality.engine.tools import PackageToolbox

__all__ = [
    "AgentCheckEngine",
    "CheckEngine",
    "EngineEvent",
    "EngineOutcome",
    "FakeEngine",
    "PackageToolbox",
]
