# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""控制台进度条。

模型调用是整条流水线里最慢的部分；P0、label 分片、成员分析等循环统一用
``tqdm`` 展示进度，避免长时间没有输出。

进度条模式下会临时把循环内的 INFO 日志（P0 每轨迹起止、模型调用、HTTP 请求）
提到 WARNING，只让进度条原地刷新；循环外的阶段汇总日志照常输出。重定向/CI
环境没有 TTY 时不启用进度条，也就保留完整日志。
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from tqdm import tqdm

# 进度条活跃期间需要静默的日志器：它们会在每个轨迹/模型调用时各打一行，
# 和进度条抢同一块控制台。
_NOISY_LOGGERS = (
    "ghrah.subject.evolution.core.ingest.goals",
    "ghrah.subject.evolution.core.members.analysis",
    "ghrah.subject.evolution.core.patches.synthesis",
    "model_client",
    "httpx",
    "httpx2",
    "openai",
)

__all__ = ["progress", "progress_enabled", "quiet_during_progress"]


def _progress_mode() -> str:
    """读取 ``EVOLUTION_PROGRESS``：auto / bar / log / off。"""
    raw = os.environ.get("EVOLUTION_PROGRESS", "auto").strip().lower()
    return raw if raw in {"auto", "bar", "log", "off"} else "auto"


def _force_disabled() -> bool:
    """``TQDM_DISABLE=1`` 是最高优先级开关。"""
    return os.environ.get("TQDM_DISABLE", "").strip() not in ("", "0")


def progress_enabled() -> bool:
    """当前是否使用进度条模式。

    - ``EVOLUTION_PROGRESS=log/off``：不用进度条，保留普通日志；
    - ``EVOLUTION_PROGRESS=bar``：强制用进度条；
    - ``auto``：普通终端和 PyCharm 控制台用进度条，重定向/CI 用日志。
    """
    if _force_disabled():
        return False
    mode = _progress_mode()
    if mode in {"log", "off"}:
        return False
    if mode == "bar":
        return True
    if os.environ.get("PYCHARM_HOSTED"):
        return True
    return sys.stderr.isatty()


@contextmanager
def quiet_during_progress() -> Iterator[None]:
    """进度条运行期间临时提高噪声日志器的级别，退出时恢复原级别。"""
    if not progress_enabled():
        yield
        return
    loggers = [logging.getLogger(name) for name in _NOISY_LOGGERS]
    previous = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.WARNING)
    try:
        yield
    finally:
        for logger, level in zip(loggers, previous, strict=True):
            logger.setLevel(level)


def progress[T](
    iterable: Iterable[T],
    *,
    desc: str,
    total: int | None = None,
    unit: str = "it",
) -> Iterable[T]:
    """给模型调用循环套一个控制台进度条。

    进度条模式下只保留进度条刷新，循环内 INFO 日志静默；非进度条模式直接
    原样迭代，日志不受影响。

    Args:
        iterable: 要遍历的轨迹/批次/成员集合。
        desc: 进度条左侧文案，标明当前阶段。
        total: 总步数；集合有 ``len`` 时传入，生成器可省略。
        unit: 步数单位，默认 ``it``。
    """
    if not progress_enabled():
        yield from iterable
        return
    with quiet_during_progress():
        yield from tqdm(
            iterable,
            desc=desc,
            total=total,
            unit=unit,
            dynamic_ncols=True,
            leave=False,
            disable=False,
        )
