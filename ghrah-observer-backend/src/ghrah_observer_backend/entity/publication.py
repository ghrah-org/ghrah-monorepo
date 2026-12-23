# SPDX-License-Identifier: Apache-2.0
"""登记的准入事实和可从同一版本读取的不可变投影。"""

from collections.abc import Mapping
from dataclasses import dataclass

from .catalog import Catalog
from .gateway import UploadRoute

DEFAULT_REQUEST_BODY_BYTES = 16 * 1024


@dataclass(frozen=True, slots=True)
class Route:
    """按受信额度解析后的精确路由。"""

    method: str
    path: str
    action: str
    upload: UploadRoute | None = None
    timeout_ms: int = 1500
    request_body_bytes: int = DEFAULT_REQUEST_BODY_BYTES

    def action_names(self) -> tuple[str, ...]:
        """返回打开同一目标所需的动作。"""
        if self.upload is None:
            return (self.action,)
        return (self.action, self.upload.append, self.upload.finish, self.upload.abort)


@dataclass(frozen=True, slots=True)
class Placement:
    """固定的父组件与插槽。"""

    parent: str
    slot: str


@dataclass(frozen=True, slots=True)
class Managed:
    """保留已见代次，包括尚未接纳就已撤销的代次。"""

    domain_id: str
    generation: int
    active: bool


@dataclass(frozen=True, slots=True)
class Legacy:
    """兼容域的单次准入。重新接纳相同域也会产生新对象。"""

    domain_id: str


type Admission = Managed | Legacy


@dataclass(frozen=True, slots=True)
class Publication:
    """一次有效发布。模块身份与实例域均不能代替发布编号。"""

    component: str
    domain_id: str
    publication_id: str
    node_id: str
    module: str
    module_asset: str
    routes: tuple[Route, ...]
    slots: frozenset[str]


type Match = tuple[Publication, Route]


@dataclass(frozen=True, slots=True)
class RegistryView:
    """全部发布参与冲突检查。只有父链完整的发布参与目录、模块和路由查询。"""

    admissions: Mapping[str, Admission]
    publications: Mapping[str, Publication]
    visible: Mapping[str, Publication]
    routes: Mapping[tuple[str, str], Match]
    catalog: Catalog
