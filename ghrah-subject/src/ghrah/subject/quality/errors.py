# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""质量检查模块的错误族。

每种错误对应一个稳定的 ``code``，供外层包按机器判据分支；``detail`` 面向人类。
与 ``ghrah.protocol.problem`` 的映射留在接线层做，领域层不依赖 wire 契约。
"""

from __future__ import annotations

__all__ = [
    "QualityBudgetExceededError",
    "QualityCheckError",
    "QualityEngineError",
    "QualityInputError",
    "QualityNotFoundError",
    "QualityNotReadyError",
    "QualityReportError",
    "QualityRequestError",
    "QualityUnavailableError",
]


class QualityCheckError(Exception):
    """质量检查错误的基类。

    Attributes:
        code: 稳定的机器判据（``invalid_input`` / ``not_found`` / …）
        detail: 人类可读说明
    """

    code: str = "internal"

    def __init__(self, detail: str = "") -> None:
        super().__init__(detail)
        self.detail = detail

    def __str__(self) -> str:
        return self.detail or self.code


class QualityRequestError(QualityCheckError):
    """请求参数不合法：``root`` 不是绝对路径、落在包内、包目录不存在等。

    与 :class:`QualityInputError` 分开：前者是**调用方参数**问题（``INVALID_ARGUMENT``），
    后者是**包内容**问题（``INVALID_PACKAGE``）。两者的处置方不同。
    """

    code = "invalid_request"


class QualityInputError(QualityCheckError):
    """包内容不合法：缺定义面、多成员未指定目标、内容不可移植等。"""

    code = "invalid_input"


class QualityNotFoundError(QualityCheckError):
    """``check_id`` 在给定根下不存在。"""

    code = "not_found"


class QualityNotReadyError(QualityCheckError):
    """任务尚未产出报告。

    Attributes:
        state: 查询时的任务状态，便于调用方决定是等还是放弃
    """

    code = "not_ready"

    def __init__(self, detail: str = "", *, state: str = "") -> None:
        super().__init__(detail)
        self.state = state


class QualityUnavailableError(QualityCheckError):
    """运行环境不可用：模型端点解析失败、报告目录不可写等。"""

    code = "unavailable"


class QualityReportError(QualityCheckError):
    """报告自检（V1–V9）不通过；属于本模块缺陷，不应正常出现。"""

    code = "invalid_report"


class QualityBudgetExceededError(QualityCheckError):
    """检查引擎超出预算（轮次 / 工具调用 / 耗时）。"""

    code = "budget_exceeded"


class QualityEngineError(QualityCheckError):
    """引擎没有产出可用结论（模型调用失败、未提交判定、提交不合法）。"""

    code = "engine_failure"
