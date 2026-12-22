"""工具交给 Core 轮次执行器的结算结果。"""


def completion_text(current: str, summary: str | None, previous: str) -> str:
    """按当前可见回复、摘要、上次可见回复的次序选择结算文本。"""
    return next(
        (value for value in (current, summary, previous) if value and value.strip()),
        "Task completed",
    )
