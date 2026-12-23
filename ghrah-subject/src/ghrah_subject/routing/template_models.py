"""只处理公开请求的模板配置结构。"""

from ..entity.template_dto import TemplateCreateInputDTO, TemplateUpdateInputDTO
from ..serialization import strict_decode, template_values


def decode[T](model: type[T], data: dict) -> T:
    """只有模板写入的 config 接受历史字段。"""
    if (
        model in (TemplateCreateInputDTO, TemplateUpdateInputDTO)
        and isinstance(data, dict)
        and isinstance(data.get("config"), dict)
    ):
        data = {**data, "config": template_values(data["config"])}
    return strict_decode(model, data)
