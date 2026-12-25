# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""由服务声明选择管理动作，在装配和实际调用时核对同一套契约。"""

from typing import TYPE_CHECKING

from .service_contract import LIFECYCLE as LIFECYCLE_CONTRACT

if TYPE_CHECKING:
    from .manifest import Service

AGENT_CONTRACT = "ghrah.core.agent/v1"
ABILITIES = "ghrah.abilities/v1"
REGISTRY = "ghrah.observer.registry/v1"

ACTIONS = {
    "ready": (LIFECYCLE_CONTRACT,),
    "publish": (LIFECYCLE_CONTRACT,),
    "check_agent_start": (LIFECYCLE_CONTRACT,),
    "admit": (LIFECYCLE_CONTRACT, AGENT_CONTRACT),
    "withdraw": (LIFECYCLE_CONTRACT, AGENT_CONTRACT),
    "publish_ui": (LIFECYCLE_CONTRACT,),
    "publish_executor": (LIFECYCLE_CONTRACT,),
    "admit_executor": (LIFECYCLE_CONTRACT, ABILITIES),
    "withdraw_executor": (LIFECYCLE_CONTRACT, ABILITIES),
}


def require(key: str, service: Service, *actions: str, contract: str | None = None) -> None:
    """核对选中角色必需的动作，拒绝由其他契约下的同名动作代替。"""
    for action in actions:
        scheme = service.lifecycle_scheme(action)
        if scheme is None or (contract and service.contract(scheme) != contract):
            raise ValueError(f"服务 {key} 缺少管理动作 {action} 或契约不匹配")


def validate_services(services: dict[str, Service]) -> None:
    """即使服务未选入开机图，也在创建内核前检查歧义与成对动作。"""
    for key, service in services.items():
        for action in ACTIONS:
            service.lifecycle_scheme(action)
        for admit, withdraw in (("admit", "withdraw"), ("admit_executor", "withdraw_executor")):
            if scheme := service.lifecycle_scheme(admit):
                require(key, service, withdraw, contract=service.contract(scheme))
        for target, publish, admit, withdraw in (
            (service.observer_target, "publish_ui", "admit", "withdraw"),
            (service.executor_target, "publish_executor", "admit_executor", "withdraw_executor"),
        ):
            if target is None:
                continue
            if not isinstance(target, str) or target not in services or target == key:
                raise ValueError(f"{key} 的 {publish} 需要独立的目标服务")
            require(key, service, publish)
            host = services[target]
            if publish == "publish_ui":
                if not host.has_contract(REGISTRY):
                    raise ValueError(f"Observer 目标缺少登记契约：{target}")
                require(target, host, "ready", admit, withdraw, contract=LIFECYCLE_CONTRACT)
            else:
                require(target, host, admit, withdraw)


def check_receipt(
    key: str, service: Service, scheme: str, action: str, arguments: dict, result: object
) -> dict:
    """仅核对当前动作约定的字段，幂等重放返回的未变更也是有效回执。"""

    def invalid(field: str) -> ValueError:
        return ValueError(f"服务生命周期回执无效：{key}/{action}，{field}")

    if not isinstance(result, dict):
        raise invalid("须返回对象")
    contract = service.contract(scheme)
    # 回执可以不重复请求字段，但不能以其他域或代次的回执证明本次操作。
    for field in ("service", "domain_id", "generation", "project_id", "agent_id", "instance_id"):
        if (
            field in result
            and field in arguments
            and (
                type(result[field]) is not type(arguments[field])
                or result[field] != arguments[field]
            )
        ):
            raise invalid(field)
    if action == "check_agent_start":
        allowed = result.get("allowed")
        if type(allowed) is not bool:
            raise invalid("allowed")
        if "recovery" in result and (allowed or result["recovery"] not in ("pause", "drop")):
            raise invalid("recovery")
    elif action == "admit" and contract == AGENT_CONTRACT and "agent_id" in arguments:
        if not arguments.get("instance_id") or "instance_id" not in result:
            raise invalid("instance_id")
    elif (
        action == "withdraw"
        and "project_id" in arguments
        and service.lifecycle_scheme("check_agent_start")
        and result
    ):
        # Subject 没有工作区绑定时可返回空对象，有绑定时须确认停止的是原实例。
        if result.get("stopped") is not True or "instance_id" not in result:
            raise invalid("stopped/instance_id")
    elif action in ("admit_executor", "withdraw_executor", "publish_executor", "publish_ui"):
        if type(result.get("changed")) is not bool:
            raise invalid("changed")
        if action == "publish_executor":
            revision = result.get("revision")
            if type(revision) is not int or revision < 0:
                raise invalid("revision")
        if action == "publish_ui" and result.get("registered") is not True:
            raise invalid("registered")
    elif service.has_contract(REGISTRY):
        if action == "ready":
            url = result.get("observer_url")
            if not isinstance(url, str) or not url.strip():
                raise invalid("observer_url")
        elif action in ("admit", "withdraw"):
            field = "admitted" if action == "admit" else "withdrawn"
            if type(result.get(field)) is not bool:
                raise invalid(field)
    return result
