"""用随包声明校验两个入口及新旧动作覆盖，不依赖源码路径。"""

import json
from collections.abc import Collection
from importlib.resources import files

from ghrah_core.project_runtime.manager_contract import ABILITY_LIST, BRANCH_CONFIGURATION

from .. import storage_settings
from ..ability_choices import ACTION as ABILITY_CHOICES
from ..ability_hosts import PUBLISH as PUBLISH_TOOLS
from ..ability_hosts import SCHEME as HOST_SCHEME
from ..agent_access import ACTION as RESOLVE_AGENT
from ..protocol import AGENT_REQUIRED
from ..routing.actions import Action
from ..template_protocol import ACTIONS, HTTP_ROOT, template_route_path
from .declarations import ROOM_ACTIONS, ROOM_PAYLOADS
from .publication import check_profiles

_CREATE_PATH = "/api/subject/project/project-agent-create"


def browser_templates(config: dict, allowed: Collection[str]) -> tuple[str, ...]:
    """传统发布只选已授权动作，受管发布还须与核定的登记描述一致。"""
    enabled = config.get("template_management", False)
    if type(enabled) is not bool:
        raise ValueError("template_management 必须是布尔值")
    permitted = tuple(a for a in ACTIONS if enabled and a in allowed)
    if "observer_publication" not in config:
        return permitted
    publication = config["observer_publication"]
    if publication is None:
        return ()
    descriptor = publication["descriptor"]
    selected = []
    creation = False
    for route in descriptor["routes"]:
        action = route["action"]
        if action == Action.PROJECT_AGENT_CREATE or route["path"] == _CREATE_PATH:
            if (
                creation
                or action != Action.PROJECT_AGENT_CREATE
                or action not in allowed
                or not config.get("agent_control")
                or descriptor.get("target") != "/scheme/project/default/browser"
                or route["method"] != "POST"
                or route["path"] != _CREATE_PATH
            ):
                raise ValueError("project_agent_create 与受管发布配置或授权不一致")
            creation = True
            continue
        if not action.startswith("template_") and not route["path"].startswith(HTTP_ROOT + "/"):
            continue
        if (
            action not in permitted
            or action in selected
            or descriptor.get("target") != "/scheme/project/default/browser"
            or route["method"] != "POST"
            or route["path"] != template_route_path(action)
        ):
            raise ValueError(f"{action} 与受管模板发布配置或授权不一致")
        selected.append(action)
    return tuple(selected)


def legacy_actions(project: Collection[str], agent_enabled: bool) -> tuple[str, ...]:
    """清点旧处理器。未装配 Agent 控制时仍核对条件注册的声明，不据此授权。"""
    disabled = () if agent_enabled else tuple(a for a in AGENT_REQUIRED if a not in Action)
    return (
        *project,
        *disabled,
        ABILITY_CHOICES,
        storage_settings.ACTION,
        *HOST_SCHEME["actions"],
        RESOLVE_AGENT,
        "publish",
        "admit",
        "withdraw",
        "check_agent_start",
        PUBLISH_TOOLS,
    )


def load_contract() -> dict:
    """该清单由构建工具从组件和服务定义提取。"""
    return json.loads(
        files(__package__).joinpath("subject_contract.json").read_text(encoding="utf-8")
    )


def _same(scope: str, actual: Collection[str], expected: Collection[str]) -> None:
    if len(set(actual)) != len(actual):
        raise ValueError(
            f"{scope} 重复动作 {sorted(key for key in set(actual) if list(actual).count(key) > 1)}"
        )
    if diff := set(actual) ^ set(expected):
        raise ValueError(f"{scope} 动作不一致 {sorted(diff)}")


def validate_contract(
    contract: dict,
    schemes: list[dict],
    actions: Collection[str],
    legacy: Collection[str],
    payloads: dict,
    project_payloads: dict,
) -> dict:
    """检查发布与分派，返回已经按最终 Scheme 校验的大载荷配置。"""
    declared = contract["schemes"]
    _same("Scheme", [s["name"] for s in schemes], declared.keys())
    for spec in schemes:
        name = spec["name"]
        expected = declared[name]
        if spec["contract"] != expected["contract"]:
            raise ValueError(f"{name} 契约不一致")
        _same(name, spec["actions"], expected["actions"])
        if spec["actions"] != expected["actions"]:
            raise ValueError(f"{name} 动作顺序不一致 {spec['actions']}")
    templates = declared["agent-templates"]["actions"]
    _same("显式分派", actions, Action)
    _same("独立模板", templates, ACTIONS)
    project_actions = declared["project"]["actions"]
    if unknown := set(actions) - set(project_actions):
        raise ValueError(f"Project 缺少显式动作 {sorted(unknown)}")
    _same("Project Room", [a for a in project_actions if a.startswith("room_")], ROOM_ACTIONS)
    check_profiles(contract["rooms"])
    _same(
        "Project 模板",
        [a for a in declared["project"]["actions"] if a.startswith("template_")],
        templates,
    )
    all_actions = {a for item in declared.values() for a in item["actions"]}
    _same("新旧分派", [*actions, *legacy], all_actions)
    if contract["scheme"] != "project" or contract["resource"] != "/browser":
        raise ValueError("模板浏览器绑定不一致")
    for name, path in (
        ("agent-templates", "/scheme/agent-template/default"),
        ("project", "/scheme/project/default"),
    ):
        binding = contract["bindings"][name]
        if binding["scheme"] != name or binding["path"] != path:
            raise ValueError(f"{name} 入口绑定不一致")
    routes = contract["routes"]
    _same(
        "管理 HTTP",
        [v["action"] for v in routes.values()],
        [*templates, Action.PROJECT_AGENT_CREATE],
    )
    if routes.get("project-agent-create") != {
        "method": "POST",
        "action": Action.PROJECT_AGENT_CREATE,
        "path": _CREATE_PATH,
        "timeout_ms": 12000,
    }:
        raise ValueError("project_agent_create 浏览器路由不一致")
    for action in templates:
        key = action.replace("_", "-")
        if routes.get(key) != {
            "method": "POST",
            "action": action,
            "path": template_route_path(action),
        }:
            raise ValueError(f"{action} 浏览器路由不一致")
    extra = {
        "project_agent_get": ["result"],
        BRANCH_CONFIGURATION: ["result"],
        ABILITY_LIST: ["result"],
    }
    project = {}
    for group in (payloads, project_payloads, ROOM_PAYLOADS, extra):
        if conflict := project.keys() & group.keys():
            raise ValueError(f"project 载荷重复声明 {sorted(conflict)}")
        project.update(group)
    effective = {
        "project": project,
        "agent-templates": payloads,
        HOST_SCHEME["name"]: {name: ["request", "result"] for name in HOST_SCHEME["actions"]},
    }
    validate_payloads(effective, declared)
    return effective


def validate_payloads(effective: dict, declared: dict) -> None:
    """核对传给 Provider 的最终方向，包含本应走普通载荷的模板查询。"""
    directions = {
        "template_create": ["request", "result"],
        "template_update": ["request", "result"],
        "template_archive": ["result"],
        "template_get": ["result"],
        "template_members": ["result"],
        "template_member_options": ["result"],
        "project_agent_create": ["request", "result"],
        "room_chat_send": ["request"],
        "room_human_input_respond": ["request"],
    }
    checked = set(Action) | set(ROOM_ACTIONS)
    for scheme in effective.keys() | {"project", "agent-templates"}:
        if scheme not in declared:
            raise ValueError(f"未知载荷入口 {scheme}")
        actual = effective.get(scheme, {})
        actions = set(declared[scheme]["actions"])
        for action in actual.keys() | (actions & checked):
            if action not in actions or (
                action in checked and actual.get(action) != directions.get(action)
            ):
                raise ValueError(f"{scheme} {action} 载荷方向不一致")
