# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按调用实例发布路由和前端构件，维护同一份登记事实。"""

import asyncio
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4

from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.rpc_requests import request_capacity

from .adapters.assets import Assets
from .adapters.targets import KernelTargets
from .desktop.applications import Applications
from .entity.catalog import Catalog
from .entity.context import RegistryError
from .entity.publication import Match, Publication
from .registration import MAX_REQUEST_BODY_BYTES, parse_placements
from .routing.decode import register
from .service.registration import Registrations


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
        applications: Applications = Applications(),
        static_modules: dict[str, str] | None = None,
    ) -> None:
        raw = {} if descriptions is None else descriptions
        if not isinstance(raw, dict) or not raw.keys() <= assets.keys():
            raise ValueError("受管发布必须引用已配置构件")
        positions = parse_placements({} if placements is None else placements, assets)
        try:
            mapped = _rpc_actions(raw, rpc_request_actions)
            approved = {key: register(data, MAX_REQUEST_BODY_BYTES) for key, data in raw.items()}
        except (RegistryError, KeyError, TypeError) as exc:
            raise ValueError("受管发布描述无效") from exc
        desktop_only = applications.desktop_only
        if not desktop_only <= assets.keys() or desktop_only.intersection(positions):
            raise ValueError("桌面应用必须是已配置的根构件")
        self.applications = applications
        static = static_modules or {}
        if not static.keys() <= desktop_only or static.keys() & approved.keys():
            raise ValueError("桌面模块必须独占已声明的根入口")
        paths, nodes = set(), set(static)
        for key, descriptor in approved.items():
            if (
                descriptor.generation is not None
                or descriptor.component != key
                or descriptor.node in nodes
            ):
                raise ValueError(f"核定的发布标识无效或节点重复 {key}")
            nodes.add(descriptor.node)
            position = positions.get(key)
            if (
                position
                and position.parent in approved
                and position.slot not in (approved[position.parent].slots or ())
            ):
                raise ValueError(f"核定的父插槽不存在 {key}")
            for route in descriptor.routes:
                pair = route.method, route.path
                if pair in paths:
                    raise ValueError(f"核定的发布路由重复 {pair}")
                paths.add(pair)
        self.assets = MappingProxyType(dict(assets))
        self.artifacts = Assets(assets)
        self.targets = KernelTargets(caller)
        self._epoch = uuid4().hex
        self._listeners: set[asyncio.Event] = set()
        self.registrations = Registrations(
            components=frozenset(assets.keys() - static.keys()),
            installed={
                key: Publication(
                    key,
                    self._epoch,
                    uuid4().hex,
                    key,
                    module,
                    self.artifacts.inspect_local(key, module),
                    (),
                    frozenset(),
                )
                for key, module in static.items()
            },
            placements=positions,
            approved=approved,
            mapped=mapped,
            rpc_bytes=request_capacity(),
            artifacts=self.artifacts,
            targets=self.targets,
            identify=lambda: uuid4().hex,
            notify=self._notify,
        )

    @property
    def publications(self) -> Mapping[str, Publication]:
        """返回提交时的全部发布，包括尚在等待父节点的构件。"""
        return self.registrations.view.publications

    def catalog(self) -> Catalog:
        """读取已提交目录。"""
        return self.registrations.view.catalog

    def visible(self, component: str) -> Publication | None:
        """只交付可见模块。"""
        return self.registrations.view.visible.get(component)

    def route(self, method: str, path: str) -> Match | None:
        """按方法和路径精确匹配可见路由。"""
        return self.registrations.view.routes.get((method, path))

    def snapshot(self) -> dict[str, object]:
        """HTTP 与事件流共用当前进程的完整目录。"""
        return self.catalog().excluding(self.applications.desktop_only).page(self._epoch)

    def _notify(self) -> None:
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
