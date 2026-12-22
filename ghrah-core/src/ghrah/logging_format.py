"""Core 日志的主题格式化基础设施，统一终端与持久文件的渲染约定。"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

_RESET = "\x1b[0m"
_DIM = "\x1b[2m"
_WARNING_COLOR = "31;1"


@dataclass(frozen=True, slots=True)
class LogTopic:
    """一个日志主题的固定标识；图标与中文名称是主要识别依据。"""

    icon: str
    label: str
    color: str


class CoreLogFormatter(logging.Formatter):
    """渲染带主题的日志记录；普通日志仍沿用标准格式。

    带 ``ghrah_topic`` 的记录使用紧凑终端样式或纯文本持久样式。
    普通记录（包括其他模块和第三方库）完全沿用传入的标准格式。
    """

    def __init__(
        self,
        *,
        color: bool,
        fmt: str | None = None,
        datefmt: str | None = None,
    ) -> None:
        """创建格式化器；``color`` 仅影响终端输出，文件日志始终为纯文本。"""
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._color = color

    def format(self, record: logging.LogRecord) -> str:
        """格式化一条日志；带主题的记录由本类渲染，其余交给标准实现。"""
        topic = getattr(record, "ghrah_topic", None)
        if not isinstance(topic, LogTopic):
            return super().format(record)
        title = str(getattr(record, "ghrah_title", ""))
        lines = tuple(str(line) for line in getattr(record, "ghrah_lines", ()))
        if self._color:
            return self._format_terminal(record, topic, title, lines)
        return self._format_persistent(record, topic, title, lines)

    def _format_persistent(
        self,
        record: logging.LogRecord,
        topic: LogTopic,
        title: str,
        lines: tuple[str, ...],
    ) -> str:
        """渲染写入文件的纯文本：保留时间、级别、来源和主题标签。"""
        prefix = f"{self.formatTime(record)} {record.levelname} {record.name}"
        label = f"{topic.icon} {topic.label}"
        first = f"{prefix} {label}"
        if title:
            first = f"{first} │ {title}"
        if not lines:
            return first
        indent = " " * (len(prefix) + 1)
        continuation = "\n".join(f"{indent}│ {line}" for line in lines)
        return f"{first}\n{continuation}"

    @staticmethod
    def _format_terminal(
        record: logging.LogRecord,
        topic: LogTopic,
        title: str,
        lines: tuple[str, ...],
    ) -> str:
        """渲染终端主题行：时间弱化，主题标签着色加粗，告警统一转红。"""
        clock = time.strftime("%H:%M:%S", time.localtime(record.created))
        stamp = f"{clock}.{int(record.msecs):03d}"
        timestamp = f"{_DIM}{stamp}{_RESET}"
        color = _WARNING_COLOR if record.levelno >= logging.WARNING else topic.color
        label = f"\x1b[{color}m{topic.icon} {topic.label}{_RESET}"
        first = f"{timestamp}  {label}"
        if title:
            first = f"{first} │ {title}"
        if not lines:
            return first
        bar = f"\x1b[{color}m│{_RESET}"
        indent = " " * (len(stamp) + 2)
        continuation = "\n".join(f"{indent}{bar} {line}" for line in lines)
        return f"{first}\n{continuation}"


# 公开类方法的占位说明：_format_persistent 与 _format_terminal 是内部渲染步骤。
