"""模板读端口的稳定排序键、筛选和只读页。"""

from dataclasses import dataclass

from .template_config import CreateConfig, TemplateSummary


@dataclass(frozen=True, slots=True)
class TemplateCursor:
    template_id: str
    revision: int


@dataclass(frozen=True, slots=True)
class TemplateFilter:
    cursor: TemplateCursor | None = None
    include_archived: bool = False
    include_history: bool = False
    query: str = ""
    template_id: str | None = None


@dataclass(frozen=True, slots=True)
class SummaryPage:
    items: tuple[TemplateSummary, ...]
    next_cursor: TemplateCursor | None


@dataclass(frozen=True, slots=True)
class CreationKey:
    principal: str
    request_id: str
    arguments: CreateConfig
