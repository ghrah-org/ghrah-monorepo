"""轮次与迭代共用的工具调用时序和分支裁剪规则。"""

from dataclasses import asdict

from .ports import ToolReader


def calls_at(
    reader: ToolReader,
    turn_id: str,
    cutoff: int,
    *,
    step: int | None = None,
    clipped: bool = False,
) -> list[dict]:
    """只投影已登记的声明和截止前的派发、收存与采用事实。"""
    result = []
    for call in reader.tools(turn_id, cutoff, step):
        item = asdict(call)
        if clipped and not item["adopted"]:
            item.update(result=None, effect=None, error_code=None, status="clipped")
        else:
            item["status"] = next(
                (k for k in ("adopted", "received", "dispatched") if item[k]), "planned"
            )
        result.append(item)
    return result
