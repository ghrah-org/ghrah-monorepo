"""模板命令决定写入内容，事务和回执由存储端口管理。"""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from ...entity.common import SubjectError
from ...entity.persistence import CreationKey
from ...entity.template_config import CreateConfig, TemplateDetail, TemplateWrite, UpdateConfig
from . import rules
from .ports import TemplateWriter
from .queries import check_ref


def _match(current: TemplateDetail, expected: int) -> None:
    if type(expected) is not int or expected < 0:
        raise SubjectError("INVALID_ARGUMENT", "修订无效")
    if current.revision != expected:
        raise SubjectError("REVISION_CONFLICT", "记录已变化，请刷新后重试")


@dataclass(frozen=True, slots=True)
class TemplateCommands:
    writer: TemplateWriter
    new_id: Callable[[], str]
    now: Callable[[], str]

    def create(self, principal: str, request_id: str, config: CreateConfig) -> TemplateWrite:
        """同主体同请求先比对原参数，只有新创建才分配身份和时间。"""
        if not re.fullmatch("[A-Za-z0-9_-]{1,128}", request_id):
            raise SubjectError("INVALID_ARGUMENT", "请求编号无效")
        key = CreationKey(principal, request_id, rules.normalize(config))

        def decide(occupied: bool) -> TemplateDetail:
            if occupied:
                raise SubjectError("CONFLICT", "同一命名空间下已有此模板名称")
            return rules.initial(key.arguments, self.new_id(), self.now())

        return self.writer.create_once(key, decide)

    def update(
        self, template_id: str, expected_revision: int, config: UpdateConfig
    ) -> TemplateWrite:
        """只在未归档的当前修订上应用补丁。"""
        check_ref(template_id, None)

        def decide(current: TemplateDetail) -> TemplateDetail:
            _match(current, expected_revision)
            if current.archived_at is not None:
                raise SubjectError("CONFLICT", "模板已归档")
            return rules.updated(current, config, self.now())

        return self.writer.revise(template_id, decide)

    def archive(self, template_id: str, expected_revision: int) -> TemplateWrite:
        """修订匹配且已归档时只返回当前详情。"""
        check_ref(template_id, None)

        def decide(current: TemplateDetail) -> TemplateDetail | None:
            _match(current, expected_revision)
            if current.archived_at is not None:
                return None
            now = self.now()
            return replace(current, updated_at=now, archived_at=now)

        return self.writer.archive(template_id, decide)
