# SPDX-License-Identifier: Apache-2.0
"""登记契约。可选字段用 None 表示未出现，外部显式 null 由解码器拒绝。"""

from dataclasses import dataclass

from .context import Effect


@dataclass(frozen=True, slots=True)
class UploadDTO:
    """上传的三个后续动作与限制。"""

    append: str
    finish: str
    abort: str
    max_bytes: int
    requires_upload_token: bool | None = None


@dataclass(frozen=True, slots=True)
class RouteDTO:
    """发布方声明的单条路由，保留缺省与显式赋值的差别。"""

    method: str
    path: str
    action: str
    timeout_ms: int | None = None
    request_body_bytes: int | str | None = None
    upload: UploadDTO | None = None


@dataclass(frozen=True, slots=True)
class RegisterInputDTO:
    """与发行版核定描述逐项比对的发布请求。"""

    component: str
    node: str
    module: str
    routes: tuple[RouteDTO, ...]
    slots: tuple[str, ...] | None = None
    target: str | None = None
    generation: int | None = None


@dataclass(frozen=True, slots=True)
class RegisterOutputDTO:
    """受管发布额外报告是否首次生效。"""

    registered: bool
    changed: bool | None
    effect: Effect


@dataclass(frozen=True, slots=True)
class ReadyInputDTO:
    """就绪查询不接受参数。"""


@dataclass(frozen=True, slots=True)
class ReadyOutputDTO:
    """本次启动的同源入口。"""

    observer_url: str
    effect: Effect


@dataclass(frozen=True, slots=True)
class InstanceDTO:
    """Manager 通用依赖通知中随附的项目实例，不能用作登记代次。"""

    project_id: str
    agent_id: str
    instance_id: str


@dataclass(frozen=True, slots=True)
class AdmitInputDTO:
    """接纳当前发布域。"""

    service: str
    domain_id: str
    generation: int | None = None
    instance: InstanceDTO | None = None
    config_revision: int | None = None


@dataclass(frozen=True, slots=True)
class AdmitOutputDTO:
    """准入记录是否改变。"""

    admitted: bool
    effect: Effect


@dataclass(frozen=True, slots=True)
class WithdrawInputDTO:
    """撤回一代受管记录或一个兼容域。"""

    domain_id: str
    service: str | None = None
    generation: int | None = None
    instance: InstanceDTO | None = None


@dataclass(frozen=True, slots=True)
class WithdrawOutputDTO:
    """撤回记录是否改变。"""

    withdrawn: bool
    effect: Effect
