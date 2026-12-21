"""生命周期发布动作的路由输入 DTO：只声明字段，不承载业务校验。"""

from dataclasses import dataclass

from ghrah.entity.common import InputDTO


@dataclass(frozen=True, slots=True)
class PublishInputDTO(InputDTO):
    """发布 Core 受管构件到观测壳的输入；字段均可选。"""

    observer_domain: str | None = None
    generation: int | None = None
