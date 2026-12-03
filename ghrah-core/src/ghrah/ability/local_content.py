# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""当前 Agent/run 的获授内容服务；只读关系库与已提交字节，不依赖 Scheme。"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ghrah.protocol.ability_tree import AbilityTreeView, TreeKey
from pydantic import TypeAdapter

from ghrah.ability.access import AbilityAccessStore, AccessError, AccessIdentity, MemberFence
from ghrah.ability.access.errors import SkillAccessError
from ghrah.ability.content import (
    ContentReadRequest,
    ContentReadResult,
    is_loadable_text,
    relative_path,
)
from ghrah.ability.loading.ability_schema import V1_SEMVER_PATTERN

if TYPE_CHECKING:
    from ghrah.ability.execution.invocation import OperationCall
    from ghrah.context.manager import ContextManager

_ADDRESS_SUFFIXES = (".md", ".markdown", ".txt")


def _looks_like_address(value: str) -> bool:
    """目录地址判定：含 ``/skills/`` 段或以技能文本扩展名结尾。

    名字形态（``alias/skill``）只有两段且是关键字，不会命中这两个条件。
    """
    return "/skills/" in value or value.endswith(_ADDRESS_SUFFIXES)


_KEY_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def safe_skill_name(value: object) -> str | None:
    """投影可诊断的成员名，目录地址只保留包身份和技能键。"""
    if not isinstance(value, str) or len(value) > 512:
        return None
    parts = value.removeprefix("read: ").split("/")
    if len(parts) <= 2 and all(_KEY_PATTERN.fullmatch(part) for part in parts):
        return "/".join(parts)
    if len(parts) not in {5, 6} or (len(parts) == 6 and not V1_SEMVER_PATTERN.fullmatch(parts[2])):
        return None
    namespace, name = parts[:2]
    role, key, filename = parts[-3:]
    if (
        role == "skills"
        and filename == "SKILL.md"
        and all(_KEY_PATTERN.fullmatch(part) for part in (namespace, name, key))
    ):
        package = namespace if namespace == name else f"{namespace}.{name}"
        return f"{package}/{key}"
    return None


class SkillTextError(ValueError):
    """已获授内容无法作为有界 UTF-8 文本读取。"""


class LocalGrantedContentProvider:
    """一次 Agent 运行独占的内容端口；授权与版本每次从领域库核验。

    装配时创建，注册成功后只允许绑定一次 run。停止或换代后旧对象永久失效，
    不借用同一主体的新运行。服务不拥有数据库连接，也不授予或选择工具；只有显式
    注入 MCP 端口时，成功读取正文才交给该端口核验部署关联并离线激活。
    """

    def __init__(
        self, store: AbilityAccessStore, agent_id: str, *, mcp_service: Any = None
    ) -> None:
        self.store = store
        self.agent_id = agent_id
        self._identity = AccessIdentity(store.scope_id, agent_id, "")
        self.mcp_service = mcp_service

    def bind_run(self, run: str) -> None:
        """由注册装配者绑定当前代次；旧服务不能重新绑定到新运行。"""
        if (
            not run
            or (self._identity.run_id and self._identity.run_id != run)
            or self.store.current_run(self.agent_id) != run
        ):
            raise ValueError("内容服务不能绑定另一运行代次")
        self._identity = replace(self._identity, run_id=run)
        if self.mcp_service is not None:
            self.mcp_service.bind_run(run)

    def validate_context(self, agent_id: str) -> None:
        """Context 显式复用服务时，核验稳定主体与当前运行。"""
        if (
            agent_id != self.agent_id
            or not self._identity.run_id
            or self.store.current_run(self.agent_id) != self._identity.run_id
        ):
            raise ValueError("Context 与内容服务的主体或运行代次不一致")

    def validate_agent(self, agent_id: str) -> None:
        """构造 Context 时先核验主体；run 由后续注册边界绑定。"""
        if agent_id != self.agent_id:
            raise ValueError("Context 与内容服务的稳定主体不一致")

    def validate_call(self, call: OperationCall) -> None:
        """执行服务与工具调用必须来自同一项目、稳定主体和运行代次。"""
        identity = call.identity
        if (
            identity.project_id != self._identity.scope_id
            or identity.agent != self.agent_id
            or not identity.run
            or identity.run != self._identity.run_id
        ):
            raise AccessError("access_denied")

    async def view(self) -> AbilityTreeView:
        """读取当前获授投影；不扫描包源，也不缓存许可结论。"""
        if self.mcp_service is not None:
            await self.mcp_service.refresh()
        return await self.store.view(self._identity, self.agent_id)

    async def skills(self) -> list[dict[str, Any]]:
        """列出获授正文及其获准子资源，名称统一为 alias/skill。"""
        return self.skill_rows(await self.view())

    @staticmethod
    def skill_rows(view: AbilityTreeView) -> list[dict[str, Any]]:
        """由一次权威投影生成目录行，不二次读取或扫描来源。"""
        return [
            {
                "full_name": f"{node.alias}/{skill.key}",
                "kind": "skill-ability",
                "description": skill.description,
                "title": skill.title,
                "alias": node.alias,
                "member": f"skill/{skill.key}",
                "instance_id": node.instance_id,
                "version_digest": node.version_digest,
                "assets": [item.model_dump() for item in skill.assets],
                "references": [item.model_dump() for item in skill.references],
                "scripts": [item.model_dump() for item in skill.scripts],
            }
            for node in view.abilities
            for skill in node.skills
            if skill.body_allowed
        ]

    async def read(
        self, alias: str, member: str, *, offset: int = 0, limit: int = 65536
    ) -> ContentReadResult:
        """按登记成员读取一块；最终读取仍由关系库核权。"""
        fence = await self.store.resolve(self._identity, alias, member)
        return await self.store.read_content(
            self._identity, fence, ContentReadRequest(offset=offset, limit=limit)
        )

    async def read_relative(self, alias: str, skill_key: str, path: str) -> ContentReadResult:
        """相对链接读取获准附件首块；二进制以标准编码结果返回。"""
        body = await self.store.resolve(self._identity, alias, f"skill/{skill_key}")
        fence = await self.store.resolve_skill_attachment(self._identity, body, path)
        return await self.store.read_content(self._identity, fence, ContentReadRequest())

    async def _read_text(
        self, fence: MemberFence, *, max_bytes: int = 1024 * 1024
    ) -> dict[str, Any]:
        """固定一个成员引用读取完整文本；跨块不重新解析版本或授权修订。"""
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("文本读取上限必须为正整数")
        description = await self.store.describe_content(self._identity, fence)
        if not is_loadable_text(description.media_type) or description.total_bytes > max_bytes:
            raise SkillTextError("内容不是允许加载的有界文本")
        data = bytearray()
        offset = 0
        while True:
            chunk = await self.store.read_chunk(
                self._identity,
                fence,
                ContentReadRequest(offset=offset, limit=self.store.read_limit),
            )
            data.extend(chunk.data)
            if chunk.next_offset is None:
                break
            offset = chunk.next_offset
        await self.store.authorize(self._identity, fence)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise SkillTextError("内容不是有效的 UTF-8 文本") from None
        return {
            **description.model_dump(),
            "alias": fence.alias,
            "uri": f"ability:{fence.alias}/{fence.member}",
            "content": text,
        }

    async def load_skill(self, full_name: str, *, path: str | None = None) -> dict[str, Any]:
        """读取一个 Skill 的完整正文，或其获授的相对文本附件。

        ``full_name`` 接受三种写法：

        - 目录里的 ``alias/skill``；
        - 只给技能键（``research``）：在**当前 Agent 已获授的技能**里匹配，唯一
          命中即可用，多个命中报歧义并列出候选；
        - 目录条目附带的 ``read: <path>`` 地址（ability 根相对路径，外部件带
          版本段）：按当前授予的实例反查。

        三种写法最终都落到同一套授权与版本校验。
        """
        reference = full_name.removeprefix("read: ")
        if _looks_like_address(reference):
            relative_path(reference)
            body = await self.store.resolve_address(self._identity, reference)
        elif "/" not in reference:
            key = TypeAdapter(TreeKey).validate_python(reference)
            body = await self.store.resolve_skill_key(self._identity, key)
        else:
            parts = reference.split("/")
            if len(parts) != 2:
                raise ValueError("Skill 名称必须为目录中的 alias/skill、技能键，或 read 地址")
            alias, skill_key = (TypeAdapter(TreeKey).validate_python(part) for part in parts)
            body = await self.store.resolve(self._identity, alias, f"skill/{skill_key}")
        name = f"{body.alias}/{body.member.removeprefix('skill/')}"
        try:
            fence = (
                await self.store.resolve_skill_attachment(self._identity, body, path)
                if path is not None
                else body
            )
            result = await self._read_text(fence)
            await self.store.authorize(self._identity, body)
            if path is None and self.mcp_service is not None:
                await self.mcp_service.skill_loaded(body)
        except AccessError as error:
            raise SkillAccessError(error.code, error.reason, full_name=name) from None
        return {"full_name": name, **result}

    async def granted_skill_names(self) -> tuple[str, ...]:
        """读取当前运行已获授的 Skill 名字，用于失败提示。"""
        return await self.store.granted_skill_names(self._identity)

    async def unload_skill(self, full_name: str) -> None:
        """显式卸载正文对应的 MCP 激活；不修改持久授权。"""
        alias, skill = full_name.split("/")
        if self.mcp_service is not None:
            await self.mcp_service.unload_skill(alias, f"skill/{skill}")

    async def load_into_context(
        self, context: ContextManager, alias: str, member: str, *, max_bytes: int = 1024 * 1024
    ) -> Any:
        """将完整文本交给唯一 Context 写侧；调用前后核验当前主体与代次。"""
        self.validate_context(context.agent_name)
        if context.ability_content is not self or context.message_factory is None:
            raise ValueError("Context 未接线该内容服务或消息工厂")
        fence = await self.store.resolve(self._identity, alias, member)
        result = await self._read_text(fence, max_bytes=max_bytes)
        self.validate_context(context.agent_name)
        if member.count("/") == 1 and self.mcp_service is not None:
            await self.mcp_service.skill_loaded(fence)
        message = context.message_factory.create_message(
            role="user", text=result["content"], source=result["uri"]
        )
        context.add_messages([message])
        return message
