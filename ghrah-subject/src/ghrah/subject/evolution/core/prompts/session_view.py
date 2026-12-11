# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""P0 语料辅助：压缩最终回答，避免大段代码块占满上下文。"""

from __future__ import annotations

import re

__all__ = ["compact_answer"]

_FENCED_BLOCK = re.compile(r"```.*?```", re.DOTALL)


def compact_answer(text: str, *, limit: int = 1200) -> str:
    """压缩最终回答：去掉大段代码块并限制长度。"""

    def _replace_block(match: re.Match[str]) -> str:
        return match.group(0) if len(match.group(0)) <= 400 else "\n[代码块已省略]\n"

    compacted = _FENCED_BLOCK.sub(_replace_block, text)
    compacted = re.sub(r"\n{3,}", "\n\n", compacted).strip()
    return _truncate(compacted, limit)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"
