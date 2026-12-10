# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
# SPDX-License-Identifier: Apache-2.0

"""从发行版许可和当前项目状态核定任务操作者。"""

import sqlite3

from ghrah_kernel.integration.identity import Subject

from .agent_store import AgentStore
from .projects import require_project
from .storage import SubjectError
from .validation import resource_id

SCHEME = "project-task-access"
CONTRACT = "ghrah.project-task-access/v1"
AUTHORIZE = "authorize_task_operator"
TASK_ACTIONS = frozenset(
    {"list", "get", "claims", "receipt", "create", "update", "transition", "complete", "verify"}
)


def task_operators(config: object, subjects: set[str]) -> dict[str, dict[str, list[str]]]:
    """解析每个 Project 显式授予已声明服务的任务动作。"""
    if not isinstance(config, dict):
        raise ValueError("task_operators 须按 Project ID 声明操作者")
    projects = {}
    for project_id, entries in config.items():
        resource_id(project_id)
        if not isinstance(entries, dict):
            raise ValueError("任务操作者须按服务 ID 声明")
        actors = {}
        for service, actions in entries.items():
            principal = Subject("ghrah", service, "service").ref
            if (
                principal not in subjects
                or not isinstance(actions, list)
                or not actions
                or any(
                    not isinstance(action, str) or action not in TASK_ACTIONS for action in actions
                )
                or len(set(actions)) != len(actions)
            ):
                raise ValueError("任务操作者须为已声明服务，并获授不重复的管理动作")
            actors[principal] = sorted(actions)
        projects[project_id] = actors
    return projects


class ProjectTaskAccess:
    """查询操作者的精确 Project 权限，并核对所指派的项目 Agent。"""

    def __init__(
        self, db: sqlite3.Connection, agents: AgentStore, operators: dict[str, dict[str, list[str]]]
    ) -> None:
        self._db = db
        self._agents = agents
        self._operators = operators

    def authorize(self, project_id: str, args: dict) -> dict:
        """由受信任务服务传入真实主体，返回此项目的有效动作。"""
        if (
            not isinstance(args, dict)
            or not {"principal"} <= args.keys() <= {"principal", "action", "assignee"}
            or not isinstance(args["principal"], str)
            or ("action" in args and not isinstance(args["action"], str))
            or ("assignee" in args and args.get("action") not in ("create", "update"))
        ):
            raise SubjectError("INVALID_ARGUMENT", "任务操作者核定请求无效")
        principal = args["principal"]
        actions = self._operators.get(project_id, {}).get(principal)
        if actions is None or ("action" in args and args["action"] not in actions):
            raise SubjectError("ACCESS_DENIED", "操作者没有此项目的任务权限")
        try:
            require_project(self._db, project_id, writable=True)
        except SubjectError as exc:
            raise SubjectError("ACCESS_DENIED", "此项目当前不可管理任务") from exc
        if (assignee := args.get("assignee")) is not None:
            try:
                self._agents.writable(project_id, assignee)
            except SubjectError as exc:
                raise SubjectError("ACCESS_DENIED", "负责人须为此项目的活动 Agent") from exc
        return {"project_id": project_id, "principal": principal, "actions": actions}
