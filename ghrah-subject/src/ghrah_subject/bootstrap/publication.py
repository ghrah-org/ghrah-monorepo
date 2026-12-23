"""核对随包的 Room 路径、实际发布描述及嵌套上传许可。"""

from collections.abc import Collection
from dataclasses import dataclass

from .. import appearance, storage_settings
from ..ability_choices import ACTION as ABILITY_CHOICES
from ..project_agents import ACTIONS as PROJECT_AGENT_ACTIONS
from ..protocol import BROWSER, MOUNT
from ..template_protocol import template_route_path
from . import room_attachments, room_chat
from .declarations import (
    LARGE_WRITES,
    ROOM_ACTIONS,
    ROOM_DIRECTORY,
    ROOM_MEMBER_ACTIONS,
    TEMPLATE_WRITES,
)

HTTP_ROOT = "/api/subject/project"


@dataclass(frozen=True, slots=True)
class RoomBrowser:
    """仅表示浏览器可见的能力，资源句柄按自身授权打开。"""

    chat: bool
    set_default: bool
    archive_history: bool
    human_input: bool
    attachments: bool


def room_browser(config: dict, allowed: Collection[str]) -> RoomBrowser:
    """完整聊天和附件组需要各自的必要许可，三个可选聊天动作单独核定。"""
    chat = config.get("room_chat", False)
    if type(chat) is not bool:
        raise ValueError("room_chat 必须是布尔值")
    if chat and (
        not config.get("agent_control") or not {room_chat.SEND, room_chat.READ} <= set(allowed)
    ):
        raise ValueError("启用 room_chat 需要项目 Agent 控制通道和 Observer 聊天动作许可")
    return RoomBrowser(
        chat=chat,
        set_default=chat and room_chat.SET_DEFAULT in allowed,
        archive_history=chat and room_chat.ARCHIVE in allowed,
        human_input=chat and room_chat.RESPOND in allowed,
        attachments=set(room_attachments.ACTIONS) <= set(allowed),
    )


def _index(routes: list[dict]) -> dict[str, dict]:
    result = {}
    paths = set()
    for route in routes:
        name, path = route["action"], route["path"]
        upload = route.get("upload", {})
        if not (
            name.startswith("room_")
            or path.startswith(("/api/subject/project/room-", "/api/project-room/"))
            or any(str(value).startswith("room_") for value in upload.values())
        ):
            continue
        if name in result or path in paths:
            raise ValueError(f"Room 重复发布 {name} {path}")
        result[name] = route
        paths.add(path)
    return result


def _actions(routes: dict[str, dict]) -> set[str]:
    names = set(routes)
    if room_attachments.BEGIN in routes:
        upload = routes[room_attachments.BEGIN]["upload"]
        names.update(upload[key] for key in ("append", "finish", "abort"))
    return names


def _compare(actual: dict, expected: dict) -> None:
    if diff := actual.keys() ^ expected.keys():
        raise ValueError(f"Room 发布动作不一致 {sorted(diff)}")
    for name, route in actual.items():
        if route != expected[name]:
            raise ValueError(f"Room 发布路径、上传或请求限制不一致 {name}")


def check_profiles(profiles: dict) -> None:
    """以服务实现核对两份静态声明。受管答复的请求上限由 Observer 独立配置。"""
    for name, full in (("project", False), ("abilities", True)):
        profile = profiles[name]
        if (profile["scheme"], profile["resource"]) != ("project", BROWSER):
            raise ValueError(f"Room {name} 浏览器绑定不一致")
        if profile["rpc_request_actions"] != ([room_chat.RESPOND] if full else []):
            raise ValueError(f"Room {name} 的 RPC 请求配置不一致")
        direct = (*ROOM_DIRECTORY, *ROOM_MEMBER_ACTIONS) if full else ROOM_DIRECTORY
        direct_routes = [
            {
                "method": "POST",
                "path": "/api/subject/project/" + a.replace("_", "-"),
                "action": a,
            }
            for a in direct
        ]
        expected = _index(direct_routes)
        if full:
            other = room_attachments.browser_routes() + room_chat.browser_routes(
                set_default=True, archive=True, human_input=True
            )
            expected = _index(direct_routes + other)
            if expected[room_chat.RESPOND].pop("request_body_bytes", None) != "rpc":
                raise ValueError("Room 传统人工答复缺少 RPC 请求限制")
        routes = _index(profile["routes"])
        _compare(routes, expected)
        if len(routes) != len(profile["routes"]) or _actions(routes) != set(
            ROOM_ACTIONS if full else ROOM_DIRECTORY
        ):
            raise ValueError(f"Room {name} 公开动作与声明不一致")


def _check_rooms(
    config: dict,
    profiles: dict,
    traditional: list[dict],
    allowed: Collection[str],
    installed: Collection[str],
) -> set[str]:
    """从许可和开关独立推导应发布的集合，核对最终描述后才发放浏览器句柄。"""
    if "observer_publication" in config and config["observer_publication"] is None:
        return set()
    enabled = set(ROOM_DIRECTORY)
    if config.get("agent_control"):
        enabled.update(ROOM_MEMBER_ACTIONS)
        if config.get("room_chat"):
            enabled.update(room_chat.ACTIONS)
    if set(room_attachments.ACTIONS) <= set(allowed):
        enabled.update(room_attachments.ACTIONS)
    enabled.intersection_update(allowed)
    if missing := enabled.difference(installed):
        raise ValueError(f"Room 发布动作未装配 {sorted(missing)}")
    expected = {
        route["action"]: route
        for route in profiles["abilities"]["routes"]
        if route["action"] in enabled
    }
    if "observer_publication" in config:
        descriptor = config["observer_publication"]["descriptor"]
        if descriptor.get("target") != MOUNT + BROWSER:
            raise ValueError("Room 受管发布目标不一致")
        actual = _index(descriptor["routes"])
    else:
        if room_chat.RESPOND in expected:
            expected[room_chat.RESPOND] = {
                **expected[room_chat.RESPOND],
                "request_body_bytes": "rpc",
            }
        actual = _index(traditional)
    _compare(actual, expected)
    if _actions(actual) != enabled:
        raise ValueError("Room 上传动作与授权不一致")
    return enabled


def browser_publication(
    config: dict,
    profiles: dict,
    observer_actions: list[str],
    installed: frozenset[str],
    browser_actions: list[str],
    template_routes: tuple[str, ...],
    room: RoomBrowser,
) -> tuple[list[dict], frozenset[str]]:
    """先校验最终登记描述，返回传统登记原件和两种模式各自可授予的动作。"""
    browser_actions = [name for name in browser_actions if name in observer_actions]
    attachment_routes = room_attachments.browser_routes() if room.attachments else []
    chat_routes = (
        room_chat.browser_routes(
            set_default=room.set_default, archive=room.archive_history, human_input=room.human_input
        )
        if room.chat
        else []
    )
    appearance_routes = appearance.browser_routes(observer_actions)
    storage_actions = (
        (storage_settings.ACTION,) if storage_settings.ACTION in observer_actions else ()
    )
    traditional_routes = (
        [
            {
                "method": "POST",
                "path": f"{HTTP_ROOT}/{name.replace('_', '-')}",
                "action": name,
                **({"timeout_ms": 12000} if name in PROJECT_AGENT_ACTIONS else {}),
                **({"request_body_bytes": "rpc"} if name in LARGE_WRITES else {}),
            }
            for name in browser_actions
        ]
        + [
            {
                "method": "POST",
                "path": template_route_path(name),
                "action": name,
                **({"request_body_bytes": "rpc"} if name in TEMPLATE_WRITES else {}),
            }
            for name in template_routes
        ]
        + attachment_routes
        + appearance_routes
        + chat_routes
        + [
            {
                "method": "GET",
                "path": storage_settings.ROUTE,
                "action": storage_settings.ACTION,
            }
            for _ in storage_actions
        ]
    )
    rooms = _check_rooms(config, profiles, traditional_routes, observer_actions, installed)
    if "observer_publication" not in config:
        routes = traditional_routes
    elif publication := config["observer_publication"]:
        routes = publication["descriptor"]["routes"]
    else:
        routes = []
    permitted = {*browser_actions, *template_routes, *storage_actions}
    if appearance_routes:
        permitted.update(appearance.ACTIONS)
    published = permitted.intersection(route["action"] for route in routes)
    published.update(rooms)
    if appearance.BEGIN in published:
        published.update(appearance.ACTIONS)
    if missing := published - installed - {*template_routes, ABILITY_CHOICES, *storage_actions}:
        raise ValueError(f"浏览器动作未装配 {sorted(missing)}")
    return traditional_routes, frozenset(published)
