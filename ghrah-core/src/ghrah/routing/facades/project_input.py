"""模型输入共享内存映射动作的薄门面。"""

from typing import Any

from ghrah.entity import (
    ActionOutcome,
    CallContext,
)
from ghrah.entity.project_input import ProjectModelInputInputDTO
from ghrah.routing.actions import Action
from ghrah.routing.routes import RouteSpec


class ProjectInputFacade:
    """把映射窗口请求转给一次性输入服务，不做 Dispatcher 特判。"""

    def __init__(self, model_inputs: Any) -> None:
        """注入模型输入快照服务。"""
        self._model_inputs = model_inputs

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出模型输入映射动作路由。"""
        return (
            RouteSpec(
                Action.PROJECT_MODEL_INPUT,
                ProjectModelInputInputDTO,
                self.project_model_input,
            ),
        )

    def project_model_input(
        self, context: CallContext, arguments: ProjectModelInputInputDTO
    ) -> ActionOutcome:
        """按一次性许可把模型输入快照写入本次共享映射窗口。"""
        window = self._model_inputs.publish(
            context, arguments.arguments, arguments.offset, arguments.target
        )
        return ActionOutcome(window, "NO_EFFECT")
