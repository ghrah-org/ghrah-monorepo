"""模板动作各自的外部输入与输出。"""

from dataclasses import dataclass

from .persistence import SummaryPage, TemplateCursor, TemplateFilter
from .template_catalog import EndpointPage, OptionPage
from .template_config import (
    CreateConfig,
    MemberSnapshot,
    TemplateDetail,
    TemplateWrite,
    UpdateConfig,
)


@dataclass(frozen=True, slots=True)
class TemplateListInputDTO(TemplateFilter):
    """按筛选条件列出模板摘要。"""


@dataclass(frozen=True, slots=True)
class TemplateListOutputDTO(SummaryPage):
    """模板摘要页。"""


@dataclass(frozen=True, slots=True)
class TemplateGetInputDTO:
    template_id: str
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class TemplateGetOutputDTO(TemplateDetail):
    """模板的完整修订。"""


@dataclass(frozen=True, slots=True)
class TemplateRevisionsInputDTO:
    template_id: str
    cursor: TemplateCursor | None = None


@dataclass(frozen=True, slots=True)
class TemplateRevisionsOutputDTO(SummaryPage):
    """单个模板的修订摘要页。"""


@dataclass(frozen=True, slots=True)
class TemplateMembersInputDTO:
    template_id: str
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class TemplateMembersOutputDTO(MemberSnapshot):
    """成员快照。"""


@dataclass(frozen=True, slots=True)
class TemplateEndpointsInputDTO:
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class TemplateEndpointsOutputDTO(EndpointPage):
    """端点名称页。"""


@dataclass(frozen=True, slots=True)
class TemplateMemberOptionsInputDTO:
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class TemplateMemberOptionsOutputDTO(OptionPage):
    """候选能力包页。"""


@dataclass(frozen=True, slots=True)
class TemplateCreateInputDTO:
    request_id: str
    config: CreateConfig


@dataclass(frozen=True, slots=True)
class TemplateCreateOutputDTO(TemplateWrite):
    """首次创建回执及本次写入证据。"""


@dataclass(frozen=True, slots=True)
class TemplateUpdateInputDTO:
    template_id: str
    expected_revision: int
    config: UpdateConfig


@dataclass(frozen=True, slots=True)
class TemplateUpdateOutputDTO(TemplateWrite):
    """追加的修订及本次写入证据。"""


@dataclass(frozen=True, slots=True)
class TemplateArchiveInputDTO:
    template_id: str
    expected_revision: int


@dataclass(frozen=True, slots=True)
class TemplateArchiveOutputDTO(TemplateWrite):
    """最新修订及本次归档证据。"""
