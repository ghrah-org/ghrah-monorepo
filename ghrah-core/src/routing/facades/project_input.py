"""模型输入共享内存映射动作的薄门面。"""

from typing import Any

from entity import (
    ActionOutcome,
    CallContext,
)

from routing.actions import Action
from routing.codec import RawArguments
from routing.errors import InvalidArgumentsError
from routing.routes import RouteSpec


class ProjectInputFacade:
    """把映射窗口请求转给一次性输入服务，不做 Dispatcher 特判。"""

    def __init__(self, model_inputs: Any) -> None:
        """注入模型输入快照服务。"""
        self._model_inputs = model_inputs

    def routes(self) -> tuple[RouteSpec, ...]:
        """显式列出模型输入映射动作路由。"""
        return (RouteSpec(Action.PROJECT_MODEL_INPUT, RawArguments, self.project_model_input),)

    def project_model_input(self, context: CallContext, arguments: RawArguments) -> ActionOutcome:
        """按一次性许可把模型输入快照写入本次共享映射窗口。"""
        values = arguments.values
        if not all(key in values for key in ("arguments", "offset", "target")):
            raise InvalidArgumentsError("模型输入映射请求缺少必要字段")
        raw_arguments = values["arguments"]
        offset = values["offset"]
        target = values["target"]
        if (
            not isinstance(offset, int)
            or isinstance(offset, bool)
            or not isinstance(target, memoryview)
        ):
            raise InvalidArgumentsError("模型输入映射参数无效")
        window = self._model_inputs.publish(context, raw_arguments, offset, target)
        return ActionOutcome(window, "NO_EFFECT")
