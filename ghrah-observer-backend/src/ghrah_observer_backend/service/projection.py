# SPDX-License-Identifier: Apache-2.0
"""从一次提交派生可见目录与精确路径索引。"""

from collections.abc import Mapping
from types import MappingProxyType

from ..entity.catalog import Catalog, Node, Parent
from ..entity.gateway import UploadRoute
from ..entity.publication import (
    DEFAULT_REQUEST_BODY_BYTES,
    Admission,
    Placement,
    Publication,
    RegistryView,
    Route,
)
from ..entity.registry_dto import RouteDTO


def resolve_route(dto: RouteDTO, rpc_bytes: int, *, mapped: bool = False) -> Route:
    """只对已核定的请求应用实际预算。"""
    upload = dto.upload
    body = dto.request_body_bytes
    if mapped or body == "rpc":
        body = rpc_bytes
    return Route(
        dto.method,
        dto.path,
        dto.action,
        UploadRoute(
            upload.append,
            upload.finish,
            upload.abort,
            upload.max_bytes,
            upload.requires_upload_token is True,
        )
        if upload
        else None,
        dto.timeout_ms or 1500,
        body if isinstance(body, int) else DEFAULT_REQUEST_BODY_BYTES,
    )


def project(
    previous: Catalog,
    admissions: Mapping[str, Admission],
    publications: Mapping[str, Publication],
    placements: Mapping[str, Placement],
) -> RegistryView:
    """分别投影完整发布集合和可见子集，只有可见目录变化产生修订。"""

    def visible(key: str) -> bool:
        while placement := placements.get(key):
            parent = publications.get(placement.parent)
            if parent is None or placement.slot not in parent.slots:
                return False
            key = placement.parent
        return True

    active = {key: item for key, item in publications.items() if visible(key)}
    routes = {(r.method, r.path): (item, r) for item in active.values() for r in item.routes}
    nodes = []
    for key, item in active.items():
        parent = None
        placement = placements.get(key)
        if placement:
            source = active[placement.parent]
            parent = Parent(source.node_id, source.domain_id)
        nodes.append(
            Node(
                item.node_id,
                item.domain_id,
                key,
                item.publication_id,
                f"/components/{key}/{item.module_asset}",
                placement.slot if placement else "main",
                parent,
            )
        )
    catalog = (
        previous if previous.nodes == tuple(nodes) else Catalog(previous.revision + 1, tuple(nodes))
    )
    return RegistryView(
        MappingProxyType(dict(admissions)),
        MappingProxyType(dict(publications)),
        MappingProxyType(active),
        MappingProxyType(routes),
        catalog,
    )
