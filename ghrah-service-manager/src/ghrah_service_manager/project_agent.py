# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""将 Project Agent 的启动身份、模型入口和宿主接纳契约隔离在适配层。"""

import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .agent_intents import resource_id
from .lifecycle import AGENT_CONTRACT, LIFECYCLE_CONTRACT, require

if TYPE_CHECKING:
    from .manifest import ProjectAgentPolicy, Service

MODEL = "ghrah.project-agent-model/v1"


def agent_key(identity: dict) -> str:
    """控制通道与直接调用共用精确的 Project 和 Agent 身份。"""
    if (
        not isinstance(identity, dict)
        or identity.keys() != {"project_id", "agent_id"}
        or not all(map(resource_id, identity.values()))
    ):
        raise ValueError("Project Agent 身份无效")
    return "project-agent:" + identity["agent_id"]


def _model(service: Service) -> str | None:
    models = [spec for spec in service.schemes if spec["contract"] == MODEL]
    if not models:
        return None
    if len(models) != 1 or "step" not in models[0]["actions"]:
        raise ValueError("Project Agent 模型方案必须唯一且提供 step")
    return models[0]["name"]


def validate_template(
    policy: ProjectAgentPolicy, services: dict[str, Service], initial: tuple[str, ...]
) -> None:
    """模板只能按项目启动，接纳者和模型方案须与所选依赖一致。"""
    subject, template = policy.subject, policy.template
    entry = services.get(template)
    if (
        entry is None
        or entry.launch.kind != "agent"
        or template in initial
        or entry.bindings
        or subject not in entry.dependencies
        or any(template in service.dependencies for service in services.values())
    ):
        raise ValueError("Project Agent 启动模板须独立声明、依赖管理服务且不含固定命名绑定")
    require(template, entry, "ready")
    require(
        subject,
        services[subject],
        "check_agent_start",
        "admit",
        "withdraw",
        contract=LIFECYCLE_CONTRACT,
    )
    hosts = [key for key in entry.dependencies if services[key].has_contract(AGENT_CONTRACT)]
    if len(hosts) > 1 or bool(hosts) != (_model(entry) is not None):
        raise ValueError("Project Agent 的模型方案与 Core 接纳服务须一一对应")
    for host in hosts:
        require(host, services[host], "admit", "withdraw", contract=AGENT_CONTRACT)


@dataclass(frozen=True, slots=True)
class ProjectAgent:
    """一次启动使用独立实例标识，所有请求均由原始身份构造。"""

    project_id: str
    agent_id: str
    instance_id: str

    @classmethod
    def create(cls, key: str, identity: dict) -> ProjectAgent:
        """只允许为匹配的动态服务签发运行身份。"""
        if agent_key(identity) != key:
            raise ValueError("Project Agent 服务与启动身份不匹配")
        return cls(identity["project_id"], identity["agent_id"], secrets.token_hex(16))

    def identity(self) -> dict:
        """向工作进程传入独立的就绪参数。"""
        return {
            "project_id": self.project_id,
            "agent_id": self.agent_id,
            "instance_id": self.instance_id,
        }

    def revision(self, ready: dict) -> int:
        """核对完整身份和 Core 的非负配置修订，初始修订为零。"""
        if any(ready.get(field) != value for field, value in self.identity().items()):
            raise ValueError("Project Agent ready 回执与启动身份不一致")
        revision = ready.get("config_revision")
        if type(revision) is not int or revision < 0:
            raise ValueError("Project Agent ready 回执缺少有效的 config_revision")
        return revision

    def model_binding(self, service: Service, record: dict, domain: str) -> tuple[str, dict] | None:
        """只允许绑定本次登记的模型方案。"""
        scheme = _model(service)
        if scheme is None:
            return None
        refs = record.get("scheme_refs")
        ref = refs.get(scheme) if isinstance(refs, dict) else None
        if (
            not isinstance(ref, dict)
            or ref.get("domain_id") != domain
            or not isinstance(ref.get("scheme_id"), str)
            or not ref["scheme_id"]
        ):
            raise ValueError("模型方案登记与启动域不一致")
        return f"/scheme/agent-model/{self.instance_id}", ref

    def admissions(
        self,
        services: dict[str, Service],
        key: str,
        domain: str,
        revision: int,
        path: str | None,
    ) -> list[tuple[str, dict, dict]]:
        """先交付工具宿主所需的归属，最后允许 Core 领取轮次。"""
        dependencies = services[key].dependencies
        core = {dep for dep in dependencies if services[dep].has_contract(AGENT_CONTRACT)}
        if core and path is None:
            raise ValueError("Core 接纳 Project Agent 需要模型入口")
        steps = []
        for dep in sorted(dependencies, key=core.__contains__):
            if dep in core:
                target = {
                    "domain_id": domain,
                    "agent_id": self.agent_id,
                    "instance_id": self.instance_id,
                }
                payload = {**target, "config_revision": revision, "model_path": path}
            else:
                target = {"domain_id": domain, **self.identity()}
                payload = {**target, "service": key, "config_revision": revision}
            steps.append((dep, payload, target))
        return steps
