# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""按调用实例发布路由和前端构件，维护同一份登记事实。"""

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from hashlib import file_digest
from pathlib import Path

from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import Subject
from ghrah_kernel.kernel_client import KernelClient
from ghrah_kernel.provider import ProviderFault
from ghrah_kernel.wire import MAX_MESSAGE_BYTES

from .contributions import Contribution, contribution_entries, parse_contributions

DEFAULT_REQUEST_BODY_BYTES = 16 * 1024
# JSON 转义可能把单个字节展开为六个字符，内核消息仍由 wire 独立限制。
MAX_REQUEST_BODY_BYTES = 6 * MAX_MESSAGE_BYTES


@dataclass(frozen=True, slots=True)
class UploadRoute:
    """流式文件路由的写入、提交、取消动作及字节上限。"""

    append: str
    finish: str
    abort: str
    max_bytes: int
    requires_upload_token: bool = False


@dataclass(frozen=True, slots=True)
class Route:
    """一条精确路径绑定到组件公开动作。"""

    method: str
    path: str
    action: str
    upload: UploadRoute | None = None
    timeout_ms: int = 1500
    request_body_bytes: int = DEFAULT_REQUEST_BODY_BYTES

    def action_names(self) -> tuple[str, ...]:
        """返回打开同一 Provider 句柄所需的动作。"""
        if self.upload is None:
            return (self.action,)
        return (self.action, self.upload.append, self.upload.finish, self.upload.abort)


@dataclass(frozen=True, slots=True)
class Placement:
    """发行版为一个构件指定的父构件与插槽。"""

    parent: str
    slot: str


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
    contributions: tuple[Contribution, ...] = ()
    inflight: int = 0
    idle: asyncio.Event = field(default_factory=asyncio.Event)

    def acquire(self) -> None:
        """标记请求已接纳。"""
        self.inflight += 1
        self.idle.clear()

    def release(self) -> None:
        """通知撤回方，最后一条在途请求已经结束。"""
        self.inflight -= 1
        if self.inflight == 0:
            self.idle.set()


def _check(value: dict, required: set[str], optional: frozenset[str] = frozenset()) -> None:
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ProviderFault("INVALID_ARGUMENT", "注册字段不完整", effect="NO_EFFECT")


def _slot(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]*", value) is not None


def _placements(raw: dict, assets: dict[str, Path]) -> dict[str, Placement]:
    if not isinstance(raw, dict) or not raw.keys() <= assets.keys():
        raise ValueError("NodeTree 位置须引用已配置构件")
    placements = {}
    for component, item in raw.items():
        if (
            not isinstance(item, dict)
            or item.keys() != {"parent", "slot"}
            or not isinstance(item["parent"], str)
            or item["parent"] not in assets
            or not _slot(item["slot"])
        ):
            raise ValueError("NodeTree 父构件或插槽无效")
        placements[component] = Placement(**item)
    if len(set(placements.values())) != len(placements):
        raise ValueError("同一父构件插槽只能挂载一个子构件")
    for component in placements:
        visited = set()
        while component in placements:
            if component in visited:
                raise ValueError("NodeTree 父子关系成环")
            visited.add(component)
            component = placements[component].parent
    return placements


class Registry:
    """让 HTTP 路由、目录和产物共享原子发布点。"""

    def __init__(
        self,
        caller: KernelClient,
        assets: dict[str, Path],
        placements: dict | None = None,
        descriptions: dict | None = None,
    ) -> None:
        self.caller = caller
        self.assets = assets
        self.placements = _placements({} if placements is None else placements, assets)
        self.admitted: dict[str, str] = {}
        self.descriptions = descriptions or {}
        self.admissions: dict[str, tuple[int, str, bool]] = {}
        self.publications: dict[str, Publication] = {}
        self.listeners: set[asyncio.Event] = set()

    def snapshot(self) -> dict:
        """生成当前可渲染节点与扩展贡献，并返回父节点的精确实例身份。"""
        nodes = []
        contributions = []
        for component in self.publications:
            item = self.visible(component)
            if item is None:
                continue
            module = f"/components/{item.component}/{item.module_asset}"
            if item.contributions:
                contributions.extend(
                    contribution_entries(item.contributions, owner=item.domain_id, module=module)
                )
                continue
            node = {
                "id": item.node_id,
                "owner": item.domain_id,
                "slot": "main",
                "module": module,
            }
            if (placement := self.placements.get(component)) is not None:
                parent = self.publications[placement.parent]
                node.update(
                    slot=placement.slot, parent={"id": parent.node_id, "owner": parent.domain_id}
                )
            nodes.append(node)
        directory: dict = {"schema": 1, "nodes": nodes}
        if contributions:
            directory["contributions"] = sorted(
                contributions, key=lambda item: (item["order"], item["point"], item["id"])
            )
        return directory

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
        for listener in self.listeners:
            listener.set()

    async def snapshots(self) -> AsyncIterator[dict | None]:
        """先交付当前目录，后续交付变更与保活。"""
        event = asyncio.Event()
        self.listeners.add(event)
        try:
            while True:
                event.clear()
                yield self.snapshot()
                while not event.is_set():
                    try:
                        await asyncio.wait_for(event.wait(), timeout=5)
                    except TimeoutError:
                        yield None
        finally:
            self.listeners.discard(event)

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

    def publish_local(self, component: str, module_name: str, specs: list[dict]) -> None:
        """登记随宿主发行的静态模块，不伪装成内核 Provider 发布。

        Args:
            component: 发行版配置中的构件键。
            module_name: 构件目录内的 JavaScript 文件名。
            specs: 该构件向通用宿主声明的 UI 扩展贡献。
        """
        if component not in self.assets or component in self.publications:
            raise ValueError(f"本地构件已登记或未配置：{component}")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+\.js", module_name):
            raise ValueError("本地构件文件名无效")
        root = self.assets[component]
        module = (root / module_name).resolve()
        if module.parent != root or not module.is_file():
            raise FileNotFoundError(f"本地构件产物不存在：{module}")
        contributions = parse_contributions(specs)
        registered = {
            item.identity
            for publication in self.publications.values()
            for item in publication.contributions
        }
        if any(item.identity in registered for item in contributions):
            raise ValueError("扩展贡献已由其他构件登记")
        with module.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        self.publications[component] = Publication(
            component=component,
            domain_id=f"local:{component}",
            handle=None,
            node_id=component,
            module=module,
            module_asset=f"{module.stem}-{digest}{module.suffix}",
            routes=(),
            contributions=contributions,
        )
        self._notify()

    async def publish(self, context: ProviderContext, data: dict) -> bool:
        """核对来源、产物和目标实例后提交整份注册。"""
        _check(
            data,
            {"component", "node", "module", "routes"},
            frozenset({"slots", "target", "generation", "contributions"}),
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
                key: value
                for key, value in data.items()
                if key not in {"generation", "contributions"}
            } != self.descriptions[component]:
                raise ProviderFault(
                    "ACCESS_DENIED", "注册描述与发行版核定输入不符", effect="NO_EFFECT"
                )
            if component in self.publications:
                return False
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
        routes = tuple(_route(item) for item in data["routes"])
        slots = data.get("slots", [])
        if (
            not isinstance(slots, list)
            or not all(map(_slot, slots))
            or len(slots) != len(set(slots))
        ):
            raise ProviderFault("INVALID_ARGUMENT", "构件插槽无效或重复", effect="NO_EFFECT")
        contributions = parse_contributions(data.get("contributions", []))
        if contributions and self.placements.get(component) is not None:
            raise ProviderFault(
                "INVALID_ARGUMENT", "扩展贡献不能同时配置插槽位置", effect="NO_EFFECT"
            )
        registered = {
            item.identity
            for publication in self.publications.values()
            for item in publication.contributions
        }
        if any(item.identity in registered for item in contributions):
            raise ProviderFault("CONFLICT", "扩展贡献已登记", effect="NO_EFFECT")
        keys = {(item.method, item.path) for item in routes}
        if len(keys) != len(routes):
            raise ProviderFault("CONFLICT", "注册包内路由重复", effect="NO_EFFECT")
        try:
            with module.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
        except OSError as exc:
            raise ProviderFault("NOT_FOUND", "构件产物不可读", effect="NO_EFFECT") from exc
        handle = None
        target_domain = None
        if routes:
            receipt = await self.caller.open_receipt(
                data["target"],
                actions=sorted({name for item in routes for name in item.action_names()}),
            )
            handle = receipt["handle_id"]
            target_domain = receipt["domain_id"]
        try:
            if (handle is not None and target_domain != domain) or not self._authorized(
                component, domain, generation
            ):
                raise ProviderFault("ACCESS_DENIED", "只可发布本实例路由", effect="NO_EFFECT")
            if managed and component in self.publications:
                if handle is not None:
                    duplicate, handle = handle, None
                    await self.caller.close(duplicate)
                return False
            if (
                component in self.publications
                or any(item.node_id == data["node"] for item in self.publications.values())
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
            self.publications[component] = Publication(
                component,
                context.caller_domain_id,
                handle,
                data["node"],
                module,
                f"{module.stem}-{digest}{module.suffix}",
                routes,
                frozenset(slots),
                contributions,
            )
        except BaseException:
            if handle is not None:
                await self.caller.close(handle)
            raise
        self._notify()
        return True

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


def _route(item: dict) -> Route:
    _check(
        item,
        {"method", "path", "action"},
        frozenset({"upload", "timeout_ms", "request_body_bytes"}),
    )
    timeout_ms = item.get("timeout_ms", 1500)
    request_body_bytes = item.get("request_body_bytes", DEFAULT_REQUEST_BODY_BYTES)
    if (
        item["method"] not in ("GET", "POST")
        or not isinstance(item["path"], str)
        or not re.fullmatch(r"/api(?:/[a-zA-Z0-9_-]+)+", item["path"])
        or not isinstance(item["action"], str)
        or not item["action"]
        or type(timeout_ms) is not int
        or not 0 < timeout_ms <= 12000
        or type(request_body_bytes) is not int
        or not 0 < request_body_bytes <= MAX_REQUEST_BODY_BYTES
        or ("request_body_bytes" in item and (item["method"] != "POST" or "upload" in item))
    ):
        raise ProviderFault("INVALID_ARGUMENT", "路由格式无效", effect="NO_EFFECT")
    upload = None
    if "upload" in item:
        fields = item["upload"]
        _check(fields, {"append", "finish", "abort", "max_bytes"}, {"requires_upload_token"})
        names = [item["action"], *(fields[key] for key in ("append", "finish", "abort"))]
        if (
            item["method"] != "POST"
            or not all(isinstance(name, str) and name for name in names)
            or len(set(names)) != 4
            or type(fields.get("requires_upload_token", False)) is not bool
            or type(fields["max_bytes"]) is not int
            or not 0 < fields["max_bytes"] <= 256 << 20
        ):
            raise ProviderFault("INVALID_ARGUMENT", "上传路由描述无效", effect="NO_EFFECT")
        upload = UploadRoute(**fields)
    return Route(
        item["method"], item["path"], item["action"], upload, timeout_ms, request_body_bytes
    )
