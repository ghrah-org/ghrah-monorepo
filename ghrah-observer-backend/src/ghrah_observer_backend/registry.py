# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按调用实例发布路由和前端构件，维护同一份登记事实。"""

import asyncio
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import file_digest
from pathlib import Path
from uuid import uuid4

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault

from .catalog import Catalog, Node, Parent
from .registration import Route, check_fields, parse_placements, parse_route, valid_slot


@dataclass(slots=True)
class Publication:
    """同一个实例的一份完整发布和正在使用的调用引用。"""

    component: str
    domain_id: str
    handle: str | None
    node_id: str
    module: Path
    module_asset: str
    routes: tuple[Route, ...]
    slots: frozenset[str] = frozenset()
    inflight: int = 0
    idle: asyncio.Event = field(default_factory=asyncio.Event)
    publication_id: str = field(default_factory=lambda: uuid4().hex)

    def acquire(self) -> None:
        """标记请求已接纳。"""
        self.inflight += 1
        self.idle.clear()

    def release(self) -> None:
        """通知撤回方，最后一条在途请求已经结束。"""
        self.inflight -= 1
        if self.inflight == 0:
            self.idle.set()


def _rpc_actions(descriptions: dict, settings: dict | None) -> dict[str, frozenset[str]]:
    """仅为发行版核定且没有固定上限的普通 POST 动作启用 RPC 请求额度。"""
    if settings is None:
        return {}
    if not isinstance(settings, dict) or not settings.keys() <= descriptions.keys():
        raise ValueError("RPC 请求额度必须指定已核定的发布者")
    result = {}
    for component, actions in settings.items():
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions):
            raise ValueError("RPC 请求额度需要动作列表")
        routes = descriptions[component]["routes"]
        selected = [route for route in routes if route["action"] in actions]
        if set(actions) != {route["action"] for route in selected} or any(
            route["method"] != "POST" or "upload" in route or "request_body_bytes" in route
            for route in selected
        ):
            raise ValueError(f"{component} 的 RPC 请求额度只适用于未设置上限的普通 POST 路由")
        result[component] = frozenset(actions)
    return result


class Registry:
    """让 HTTP 路由、目录和产物共享原子发布点。"""

    def __init__(
        self,
        caller: KernelClient,
        assets: dict[str, Path],
        placements: dict | None = None,
        descriptions: dict | None = None,
        *,
        rpc_request_actions: dict | None = None,
    ) -> None:
        self.caller = caller
        self.assets = assets
        self.placements = parse_placements({} if placements is None else placements, assets)
        self.admitted: dict[str, str] = {}
        self.descriptions = descriptions or {}
        self._rpc_actions = _rpc_actions(self.descriptions, rpc_request_actions)
        self.admissions: dict[str, tuple[int, str, bool]] = {}
        self.publications: dict[str, Publication] = {}
        self._revision = 0
        self._listeners: set[asyncio.Event] = set()

    def catalog(self) -> Catalog:
        """在一次同步读取中取得可见发布及其精确父链。"""
        nodes = []
        for component in self.publications:
            item = self.visible(component)
            if item is None:
                continue
            parent = None
            slot = "main"
            if placement := self.placements.get(component):
                source = self.publications[placement.parent]
                parent = Parent(source.node_id, source.domain_id)
                slot = placement.slot
            nodes.append(
                Node(
                    item.node_id,
                    item.domain_id,
                    component,
                    item.publication_id,
                    f"/components/{component}/{item.module_asset}",
                    slot,
                    parent,
                )
            )
        return Catalog(self._revision, tuple(nodes))

    def snapshot(self) -> dict[str, object]:
        """提供固定挂载目录，保持原有事件流与 HTTP 接口。"""
        return self.catalog().directory()

    def visible(self, component: str) -> Publication | None:
        """返回发布仍能挂到完整父链上的构件。"""
        item = self.publications.get(component)
        if item is None:
            return None
        while (placement := self.placements.get(component)) is not None:
            parent = self.publications.get(placement.parent)
            if parent is None or placement.slot not in parent.slots:
                return None
            component = placement.parent
        return item

    def _notify(self) -> None:
        self._revision += 1
        for listener in self._listeners:
            listener.set()

    @contextmanager
    def changes(self) -> Iterator[asyncio.Event]:
        """订阅登记变化，允许合并通知，消费者醒来后读取完整目录。"""
        event = asyncio.Event()
        self._listeners.add(event)
        try:
            yield event
        finally:
            self._listeners.discard(event)

    async def snapshots(self) -> AsyncIterator[dict[str, object] | None]:
        """先交付当前目录，后续交付变更与保活。"""
        with self.changes() as event:
            while True:
                event.clear()
                yield self.snapshot()
                while not event.is_set():
                    try:
                        await asyncio.wait_for(event.wait(), timeout=5)
                    except TimeoutError:
                        yield None

    def route(self, method: str, path: str) -> tuple[Publication, Route] | None:
        """定位当前可用的精确路由。"""
        return next(
            (
                (item, route)
                for item in self.publications.values()
                if self.visible(item.component)
                for route in item.routes
                if (route.method, route.path) == (method, path)
            ),
            None,
        )

    def admit(self, component: str, domain_id: str) -> bool:
        """接纳可提供构件的精确活动实例。"""
        if component not in self.assets:
            return False
        existing = self.admitted.get(component)
        if existing is not None and existing != domain_id:
            raise ProviderFault("CONFLICT", "组件已有活动实例", effect="NO_EFFECT")
        self.admitted[component] = domain_id
        return existing is None

    async def admit_managed(self, component: str, domain: str, generation: int) -> bool:
        """登记新代次，先使旧域的准入和可见路由失效。"""
        self._check_admission(component, domain, generation)
        entry = self.admissions.get(component)
        if entry is not None and generation <= entry[0]:
            if entry == (generation, domain, True):
                return False
            raise ProviderFault("STALE_REFERENCE", "Observer 登记代次已失效", effect="NO_EFFECT")
        self.admissions[component] = (generation, domain, True)
        if old := self.publications.pop(component, None):
            self._notify()
            await self._release(old)
        return True

    def _check_admission(self, component: str, domain: str, generation: int) -> None:
        if (
            not isinstance(component, str)
            or component not in self.descriptions
            or not isinstance(domain, str)
            or not domain
            or type(generation) is not int
            or generation <= 0
        ):
            raise ProviderFault("INVALID_ARGUMENT", "无效的 Observer 登记身份", effect="NO_EFFECT")

    def _authorized(self, component: str, domain: str, generation: int | None) -> bool:
        if component in self.descriptions:
            return type(generation) is int and self.admissions.get(component) == (
                generation,
                domain,
                True,
            )
        return generation is None and self.admitted.get(component) == domain

    async def withdraw_managed(self, component: str, domain: str, generation: int) -> bool:
        """记录撤销代次，后到的接纳或发布不能恢复资格。"""
        self._check_admission(component, domain, generation)
        entry = self.admissions.get(component)
        if entry is not None and (
            generation < entry[0] or (generation == entry[0] and domain != entry[1])
        ):
            return False
        self.admissions[component] = (generation, domain, False)
        item = self.publications.get(component)
        if item is not None and (
            item.domain_id == domain or (entry is not None and generation > entry[0])
        ):
            del self.publications[component]
            self._notify()
            await self._release(item)
        return entry != (generation, domain, False)

    def _source(self, context: ProviderContext, data: dict) -> str | None:
        check_fields(
            data,
            {"component", "node", "module", "routes"},
            frozenset({"slots", "target", "generation"}),
        )
        component = data["component"]
        generation = data.get("generation")
        domain = context.caller_domain_id
        if (
            not isinstance(component, str)
            or component not in self.assets
            or context.principal != Subject("ghrah", component, "service").ref
            or domain is None
            or not self._authorized(component, domain, generation)
        ):
            raise ProviderFault("ACCESS_DENIED", "注册来源与组件不匹配", effect="NO_EFFECT")
        managed = component in self.descriptions
        if managed:
            if {
                key: value for key, value in data.items() if key != "generation"
            } != self.descriptions[component]:
                raise ProviderFault(
                    "ACCESS_DENIED", "注册描述与发行版核定输入不符", effect="NO_EFFECT"
                )
            if component in self.publications:
                return None
        return domain

    def _prepare(self, domain: str, data: dict) -> Publication:
        component = data["component"]
        if (
            not isinstance(data["module"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]+\.js", data["module"])
            or not isinstance(data["node"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_.-]+", data["node"])
            or not isinstance(data["routes"], list)
            or (bool(data["routes"]) and not isinstance(data.get("target"), str))
            or (not data["routes"] and "target" in data)
        ):
            raise ProviderFault("INVALID_ARGUMENT", "构件或路由描述无效", effect="NO_EFFECT")
        root = self.assets[component]
        module = (root / data["module"]).resolve()
        if module.parent != root or not module.is_file():
            raise ProviderFault("NOT_FOUND", "构件产物不存在", effect="NO_EFFECT")
        rpc_actions = self._rpc_actions.get(component, ())
        routes = tuple(
            parse_route(
                {**item, "request_body_bytes": "rpc"}
                if rpc_actions and item["action"] in rpc_actions
                else item
            )
            for item in data["routes"]
        )
        slots = data.get("slots", [])
        if (
            not isinstance(slots, list)
            or not all(map(valid_slot, slots))
            or len(slots) != len(set(slots))
        ):
            raise ProviderFault("INVALID_ARGUMENT", "构件插槽无效或重复", effect="NO_EFFECT")
        keys = {(item.method, item.path) for item in routes}
        if len(keys) != len(routes):
            raise ProviderFault("CONFLICT", "注册包内路由重复", effect="NO_EFFECT")
        try:
            with module.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
        except OSError as exc:
            raise ProviderFault("NOT_FOUND", "构件产物不可读", effect="NO_EFFECT") from exc
        return Publication(
            component,
            domain,
            None,
            data["node"],
            module,
            f"{module.stem}-{digest}{module.suffix}",
            routes,
            frozenset(slots),
        )

    def _commit(self, candidate: Publication, generation: int | None) -> bool:
        component = candidate.component
        keys = {(route.method, route.path) for route in candidate.routes}
        managed = component in self.descriptions
        if not self._authorized(component, candidate.domain_id, generation):
            raise ProviderFault("ACCESS_DENIED", "只可发布本实例路由", effect="NO_EFFECT")
        if managed and component in self.publications:
            return False
        if (
            component in self.publications
            or any(item.node_id == candidate.node_id for item in self.publications.values())
            or any(
                (route.method, route.path) in keys
                for item in self.publications.values()
                for route in item.routes
            )
        ):
            raise ProviderFault("CONFLICT", "构件或路由已登记", effect="NO_EFFECT")
        if (placement := self.placements.get(component)) is not None:
            parent = self.visible(placement.parent)
            if not managed and (parent is None or placement.slot not in parent.slots):
                raise ProviderFault("NOT_FOUND", "父构件或插槽未发布", effect="NO_EFFECT")
        self.publications[component] = candidate
        self._notify()
        return True

    async def publish(self, context: ProviderContext, data: dict) -> bool:
        """打开句柄后重新核对发布资格，同步提交或释放未被接纳的句柄。"""
        domain = self._source(context, data)
        if domain is None:
            return False
        candidate = self._prepare(domain, data)
        generation = data.get("generation")
        if not candidate.routes:
            return self._commit(candidate, generation)

        receipt = await self.caller.open_receipt(
            data["target"],
            actions=sorted({name for route in candidate.routes for name in route.action_names()}),
        )
        candidate.handle = receipt["handle_id"]
        committed = False
        try:
            if receipt["domain_id"] != domain:
                raise ProviderFault("ACCESS_DENIED", "只可发布本实例路由", effect="NO_EFFECT")
            committed = self._commit(candidate, generation)
            return committed
        finally:
            if not committed:
                await self.caller.close(candidate.handle)

    async def withdraw(self, domain_id: str) -> bool:
        """撤回精确实例，停止新请求并等待已接纳请求。"""
        admitted = next((key for key, value in self.admitted.items() if value == domain_id), None)
        if admitted is not None:
            del self.admitted[admitted]
        item = next((pub for pub in self.publications.values() if pub.domain_id == domain_id), None)
        if item is None:
            return admitted is not None
        del self.publications[item.component]
        self._notify()
        await self._release(item)
        return True

    async def _release(self, item: Publication) -> None:
        try:
            if item.inflight:
                try:
                    await asyncio.wait_for(item.idle.wait(), timeout=1)
                except TimeoutError:
                    pass
        finally:
            if item.handle is not None:
                await self.caller.close(item.handle)
