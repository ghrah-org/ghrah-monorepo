# SPDX-License-Identifier: Apache-2.0
"""准入、发布和撤回共用一个提交点。外部等待只发生在提交之前或之后。"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace

from ..entity.catalog import Catalog
from ..entity.context import RegistryError
from ..entity.publication import Admission, Legacy, Managed, Placement, Publication, RegistryView
from ..entity.registry_dto import RegisterInputDTO
from .ports import Artifacts, Targets
from .projection import project, resolve_route


class Registrations:
    """单个 Observer 进程内唯一的登记写者。"""

    def __init__(
        self,
        *,
        components: frozenset[str],
        installed: Mapping[str, Publication] | None = None,
        placements: Mapping[str, Placement],
        approved: Mapping[str, RegisterInputDTO],
        mapped: Mapping[str, frozenset[str]],
        rpc_bytes: int,
        artifacts: Artifacts,
        targets: Targets,
        identify: Callable[[], str],
        notify: Callable[[], None],
    ) -> None:
        self._components = components
        self._placements = dict(placements)
        self._approved = dict(approved)
        self._mapped = dict(mapped)
        self._rpc_bytes = rpc_bytes
        self._artifacts = artifacts
        self._targets = targets
        self._identify = identify
        self._notify = notify
        self._view = project(Catalog(0, ()), {}, installed or {}, self._placements)
        self._stopped = False

    @property
    def view(self) -> RegistryView:
        """一次读取绑定所有准入、发布与查询结果。"""
        return self._view

    def _running(self) -> None:
        if self._stopped:
            raise RegistryError("PROVIDER_UNAVAILABLE", "登记服务已停止接纳")

    def _commit(
        self, admissions: Mapping[str, Admission], publications: Mapping[str, Publication]
    ) -> None:
        previous = self._view.catalog
        self._view = project(previous, admissions, publications, self._placements)
        if self._view.catalog is not previous:
            self._notify()

    async def _change(self, key: str, next_entry: Admission | None) -> bool:
        admissions = dict(self._view.admissions)
        publications = dict(self._view.publications)
        if next_entry is None:
            del admissions[key]
        else:
            admissions[key] = next_entry
        old = publications.pop(key, None)
        self._commit(admissions, publications)
        if old is not None and old.routes:
            await self._targets.retire(old.publication_id)
        return True

    async def admit(self, component: str, domain: str, generation: int | None) -> bool:
        """受管服务须携带精确代次。重复接纳不会重建发布。"""
        self._running()
        existing = self._view.admissions.get(component)
        if generation is None:
            if component in self._approved:
                raise RegistryError("INVALID_ARGUMENT", "受管接纳缺少代次")
            if component not in self._components:
                return False
            if existing is not None:
                if existing.domain_id != domain:
                    raise RegistryError("CONFLICT", "组件已有活动实例")
                return False
            return await self._change(component, Legacy(domain))
        if component not in self._approved:
            raise RegistryError("INVALID_ARGUMENT", "未核定的受管组件")
        entry = Managed(domain, generation, True)
        if existing == entry:
            return False
        if isinstance(existing, Managed) and generation <= existing.generation:
            raise RegistryError("STALE_REFERENCE", "Observer 登记代次已失效")
        return await self._change(component, entry)

    async def withdraw(self, component: str | None, domain: str, generation: int | None) -> bool:
        """受管撤销记录保留至更高代次。通用依赖清理只能命中唯一兼容记录。"""
        self._running()
        entries = self._view.admissions
        if generation is None:
            keys = [
                k for k, v in entries.items() if isinstance(v, Legacy) and v.domain_id == domain
            ]
            if len(keys) > 1:
                raise RegistryError("CONFLICT", "域对应多个兼容组件")
            if keys:
                return await self._change(keys[0], None)
            if any(
                isinstance(entry, Managed) and entry.domain_id == domain
                for entry in entries.values()
            ):
                logging.getLogger(__name__).info("忽略未携带代次的受管域撤回")
            return False
        if component is None or component not in self._approved:
            raise RegistryError("INVALID_ARGUMENT", "未核定的受管组件")
        existing = entries.get(component)
        if isinstance(existing, Managed) and (
            generation < existing.generation
            or (
                generation == existing.generation
                and (domain != existing.domain_id or not existing.active)
            )
        ):
            return False
        return await self._change(component, Managed(domain, generation, False))

    def _check(
        self,
        descriptor: RegisterInputDTO,
        domain: str,
        generation: int | None,
        expected: Admission | None = None,
    ) -> Admission | None:
        self._running()
        key = descriptor.component
        admission = self._view.admissions.get(key)
        if (
            admission is None
            or admission.domain_id != domain
            or (expected is not None and admission is not expected)
            or (
                isinstance(admission, Managed)
                and (not admission.active or admission.generation != generation)
            )
            or (isinstance(admission, Legacy) and generation is not None)
        ):
            raise RegistryError("ACCESS_DENIED", "只可发布本实例路由")
        if isinstance(admission, Managed):
            if self._approved[key] != descriptor:
                raise RegistryError("ACCESS_DENIED", "注册描述与发行版核定输入不符")
            if key in self._view.publications:
                return None

        paths = {(r.method, r.path) for r in descriptor.routes}
        if len(paths) != len(descriptor.routes):
            raise RegistryError("CONFLICT", "注册包内路由重复")
        for item in self._view.publications.values():
            if (
                key == item.component
                or descriptor.node == item.node_id
                or any((r.method, r.path) in paths for r in item.routes)
            ):
                raise RegistryError("CONFLICT", "构件或路由已登记")
        if isinstance(admission, Legacy) and (placement := self._placements.get(key)):
            parent = self._view.visible.get(placement.parent)
            if parent is None or placement.slot not in parent.slots:
                raise RegistryError("NOT_FOUND", "父构件或插槽未发布")
        return admission

    async def register(
        self,
        publisher: str | None,
        domain: str | None,
        request: RegisterInputDTO,
    ) -> bool:
        """预检、准备候选、重新核验资格，在最后一次检查后同步发布。"""
        key = request.component
        if publisher != key or domain is None:
            raise RegistryError("ACCESS_DENIED", "注册来源与组件不匹配")
        generation = request.generation
        descriptor = replace(request, generation=None)
        admission = self._check(descriptor, domain, generation)
        if admission is None:
            return False
        mapped = self._mapped.get(key, frozenset())
        routes = tuple(
            resolve_route(r, self._rpc_bytes, mapped=r.action in mapped) for r in descriptor.routes
        )
        token = self._identify()
        asset = await self._artifacts.inspect(key, descriptor.module)
        candidate = Publication(
            key,
            domain,
            token,
            descriptor.node,
            descriptor.module,
            asset,
            routes,
            frozenset(descriptor.slots or ()),
        )
        committed = False
        try:
            if descriptor.target is not None:
                if self._check(descriptor, domain, generation, admission) is None:
                    return False
                names = tuple(sorted({a for r in routes for a in r.action_names()}))
                actual = await self._targets.prepare(token, descriptor.target, names)
                if actual != domain:
                    raise RegistryError("ACCESS_DENIED", "只可发布本实例路由")
            if self._check(descriptor, domain, generation, admission) is None:
                return False
            self._commit(self._view.admissions, {**self._view.publications, key: candidate})
            committed = True
            return True
        finally:
            if routes and not committed:
                await self._targets.retire(token)

    def stop(self) -> None:
        """停机先封闭接纳并使旧快照失效，已借出的资源由宿主收尾。"""
        self._stopped = True
        self._commit({}, {})
