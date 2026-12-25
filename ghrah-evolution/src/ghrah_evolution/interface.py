# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""通过 Observer 的 Subject 接口读取项目轨迹，并落成自进化可读的会话快照。

自进化运行在同源 Observer 内，轨迹事实由 Subject 接口权威提供；本模块只做
HTTP 读取与格式转换，不直接打开任何 action-chain 数据库。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from ghrah_evolution.snapshot import build_rows, snapshot_path, write_snapshot

__all__ = [
    "InterfaceError",
    "TrajectoryInterface",
    "TrajectorySnapshot",
]


class InterfaceError(RuntimeError):
    """Subject 接口不可读或返回错误。"""


class TrajectorySnapshot:
    """一次轨迹选择的快照位置与展示信息。"""

    def __init__(
        self,
        *,
        path: Path,
        session_id: str,
        branch_id: str,
        title: str,
        node_count: int,
        started_at: str,
        updated_at: str,
        ability_names: tuple[str, ...],
    ) -> None:
        self.path = path
        self.session_id = session_id
        self.branch_id = branch_id
        self.title = title
        self.node_count = node_count
        self.started_at = started_at
        self.updated_at = updated_at
        self.ability_names = ability_names


class TrajectoryInterface:
    """Subject 轨迹接口的只读客户端。"""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    # ------------------------------------------------------------------ HTTP

    async def _call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base}/api/subject/project/{action.replace('_', '-')}"
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(url, json=body)
        except httpx.HTTPError as exc:
            raise InterfaceError(f"轨迹接口不可达: {url}: {exc}") from exc
        if response.status_code >= 400:
            raise InterfaceError(f"轨迹接口拒绝 {action}: {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise InterfaceError(f"轨迹接口返回非 JSON: {action}") from exc
        if not isinstance(payload, dict):
            raise InterfaceError(f"轨迹接口返回结构非法: {action}")
        return payload

    @staticmethod
    def _items(payload: dict[str, Any]) -> list[dict[str, Any]]:
        items = payload.get("items")
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict)]

    async def list_projects(self) -> list[dict[str, Any]]:
        """列出未归档项目。"""
        return self._items(await self._call("project_list", {}))

    async def list_agents(self, project_id: str) -> list[dict[str, Any]]:
        """列出项目内 Agent。"""
        return self._items(await self._call("project_agent_list", {"project_id": project_id}))

    async def branches(self, project_id: str, agent_id: str) -> list[dict[str, Any]]:
        """列出 Agent 的轨迹分支。"""
        return self._items(
            await self._call(
                "project_agent_chain_branches",
                {"project_id": project_id, "agent_id": agent_id},
            )
        )

    async def history(
        self,
        project_id: str,
        agent_id: str,
        branch_id: str,
        *,
        before: str | None = None,
    ) -> dict[str, Any]:
        """读取一页链历史（倒序），返回该页节点与游标。"""
        body: dict[str, Any] = {
            "project_id": project_id,
            "agent_id": agent_id,
            "branch_id": branch_id,
        }
        if before is not None:
            body["before"] = before
        return await self._call("project_agent_chain_history", body)

    async def turn(
        self,
        project_id: str,
        agent_id: str,
        branch_id: str,
        turn_id: str,
    ) -> dict[str, Any]:
        """读取轮次详情（用户输入、步骤输出与最终回复）。"""
        return await self._call(
            "project_agent_chain_turn",
            {
                "project_id": project_id,
                "agent_id": agent_id,
                "branch_id": branch_id,
                "turn_id": turn_id,
            },
        )

    async def list_branches(self) -> list[dict[str, Any]]:
        """列出项目轨迹：返回项目、Agent 与分支的平铺记录。"""
        records: list[dict[str, Any]] = []
        for project in await self.list_projects():
            pid = str(project.get("project_id") or "")
            if not pid:
                continue
            for agent in await self.list_agents(pid):
                aid = str(agent.get("agent_id") or "")
                if not aid:
                    continue
                for branch in await self.branches(pid, aid):
                    records.append(
                        {
                            "project_id": pid,
                            "project_name": str(project.get("name") or ""),
                            "agent_id": aid,
                            "agent_name": str(agent.get("name") or ""),
                            "branch": branch,
                        }
                    )
        return records

    async def listing(self) -> list[dict[str, Any]]:
        """列出全部轨迹分支及其展示信息，按活动时间倒序。"""
        items: list[dict[str, Any]] = []
        for record in await self.list_branches():
            project_id = str(record["project_id"])
            agent_id = str(record["agent_id"])
            branch = record["branch"]
            branch_id = str(branch.get("branch_id") or "")
            if not branch_id:
                continue
            try:
                page = await self.history(project_id, agent_id, branch_id)
            except InterfaceError:
                continue
            events = self._items(page)
            node_count = int(events[0].get("sequence") or 0) if events else 0
            title = str(record.get("agent_name") or "")
            if events:
                title = await self._title(project_id, agent_id, branch_id, events[0], title)
            items.append(
                {
                    **record,
                    "session_id": f"{project_id}:{agent_id}:{branch_id}",
                    "branch_id": branch_id,
                    "title": title or "未命名轨迹",
                    "node_count": node_count,
                    "started_at": str(branch.get("received_at") or ""),
                    "updated_at": str(branch.get("activity_at") or ""),
                }
            )
        items.sort(key=lambda item: str(item["updated_at"]), reverse=True)
        return items

    async def _title(
        self,
        project_id: str,
        agent_id: str,
        branch_id: str,
        event: dict[str, Any],
        fallback: str,
    ) -> str:
        turn_id = str(event.get("turn_id") or "")
        if not turn_id:
            return fallback
        try:
            turn = await self.turn(project_id, agent_id, branch_id, turn_id)
        except InterfaceError:
            return fallback
        text = str(turn.get("text") or "").strip()
        return text[:160] if text else fallback

    # -------------------------------------------------------------- snapshot

    async def snapshots(
        self, directory: Path, records: list[dict[str, Any]]
    ) -> list[TrajectorySnapshot]:
        """把多条轨迹分支拉取成会话快照。"""
        snapshots: list[TrajectorySnapshot] = []
        for record in records:
            snapshots.append(
                await self.snapshot(
                    directory,
                    project_id=str(record["project_id"]),
                    project_name=str(record.get("project_name") or ""),
                    agent_id=str(record["agent_id"]),
                    agent_name=str(record.get("agent_name") or ""),
                    branch=record["branch"],
                )
            )
        return snapshots

    async def snapshot(
        self,
        directory: Path,
        *,
        project_id: str,
        project_name: str,
        agent_id: str,
        agent_name: str,
        branch: dict[str, Any],
    ) -> TrajectorySnapshot:
        """拉取一条分支的全部轮次并写成自进化会话库。"""
        branch_id = str(branch.get("branch_id") or "")
        if not branch_id:
            raise InterfaceError("分支缺少 branch_id")
        events, first_page = await self._events(project_id, agent_id, branch_id)
        if not events:
            raise InterfaceError("分支没有链节点")
        turns: dict[str, dict[str, Any]] = {}
        for event in events:
            turn_id = str(event.get("turn_id") or "")
            if not turn_id or turn_id in turns:
                continue
            turns[turn_id] = await self.turn(project_id, agent_id, branch_id, turn_id)
        session_id = f"{project_id}:{agent_id}:{branch_id}"
        rows = build_rows(session_id, events, turns)
        title = _title(turns) or agent_name or "未命名轨迹"
        started = str(first_page.get("received_at") or rows[0]["timestamp"])
        updated = str(branch.get("activity_at") or rows[-1]["timestamp"] or started)
        path = snapshot_path(directory, session_id)
        write_snapshot(
            path,
            session_id=session_id,
            agent_name=agent_name,
            title=title,
            branch=branch,
            branch_id=branch_id,
            rows=rows,
            started=started,
            updated=updated,
        )
        return TrajectorySnapshot(
            path=path,
            session_id=session_id,
            branch_id=branch_id,
            title=title,
            node_count=len(rows),
            started_at=started,
            updated_at=updated,
            ability_names=(),
        )

    async def _events(
        self, project_id: str, agent_id: str, branch_id: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        events: list[dict[str, Any]] = []
        first_page: dict[str, Any] = {}
        before: str | None = None
        for _ in range(200):
            page = await self.history(project_id, agent_id, branch_id, before=before)
            items = self._items(page)
            if not items:
                break
            if not first_page:
                first_page = items[0]
            events.extend(items)
            before = page.get("next_cursor")
            if not before:
                break
        events.sort(key=lambda item: int(item.get("sequence") or 0))
        return events, first_page


def _title(turns: dict[str, dict[str, Any]]) -> str:
    for turn in turns.values():
        text = str(turn.get("text") or "").strip()
        if text:
            return text[:160]
    return ""
