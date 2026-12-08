"""Workspace 试算与 Linux Shell 执行共用的路径和回执。"""

import asyncio
import hashlib
import json
import math
from dataclasses import dataclass

from ghrah.ability.builtin.fs_tools import WorkspaceFileScope
from ghrah_kernel.provider import ProviderResult

from .linux_sandbox import Mounts, backend_available, execute_linux_shell, prepare_mounts
from .storage import SubjectError
from .validation import request_key, text
from .workspace_file_write import file_write
from .workspace_runs import WorkspaceRuns

DEFAULT_TIMEOUT = 300
OUTPUT_LIMIT = 1536


@dataclass(frozen=True, slots=True)
class Plan:
    """受信运行和路径授权固定后的一次沙箱计划。"""

    view: dict
    mounts: Mounts | None = None


class WorkspaceEffects:
    """为受信 Agent 宿主提供不产生效果的权限试算和执行。"""

    def __init__(self, runs: WorkspaceRuns, timeout: float = DEFAULT_TIMEOUT) -> None:
        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= 300
        ):
            raise ValueError("workspace_shell_timeout_seconds 须在 0 到 300 秒之间")
        self._runs = runs
        self._timeout = timeout
        self._active: dict[tuple[str, str, str], set[asyncio.Task]] = {}

    def _plan(
        self, owner: str, project: str, agent: str, instance: str, working_dir: str | None
    ) -> Plan:
        self._runs.require(owner, project, agent, instance)
        base = {
            "project_id": project,
            "agent_id": agent,
            "instance_id": instance,
            "backend": "bubblewrap",
            "network": "disabled",
        }
        try:
            scope = self._runs.scope(owner, project, agent, instance, working_dir)
            mounts = prepare_mounts(
                str(scope.cwd),
                tuple(map(str, scope.read)),
                tuple(map(str, scope.write)),
                tuple(map(str, scope.excluded)),
            )
        except SubjectError as exc:
            if exc.code == "INVALID_ARGUMENT":
                raise
            return Plan(
                {**base, "decision": "deny", "reason": {"code": exc.code, "message": str(exc)}}
            )
        except (ValueError, OSError) as exc:
            return Plan(
                {
                    **base,
                    "decision": "deny",
                    "reason": {"code": "INVALID_MOUNTS", "message": str(exc)},
                }
            )
        if not backend_available():
            return Plan(
                {
                    **base,
                    "decision": "deny",
                    "reason": {
                        "code": "SANDBOX_UNAVAILABLE",
                        "message": "Linux Bubblewrap 不可用",
                    },
                }
            )
        preview = {
            **base,
            "decision": "allow",
            "revision": scope.revision,
            "cwd": str(mounts.directory),
            "read_roots": list(map(str, mounts.read)),
            "write_roots": list(map(str, mounts.write)),
            "runtime_read_paths": mounts.runtime_read_paths,
            "private_tmp": "/tmp",
            "requires_approval": True,
            "timeout_ms": math.ceil(self._timeout * 1000),
        }
        encoded = json.dumps(preview, sort_keys=True, ensure_ascii=False).encode()
        if len(encoded) > 8000:
            return Plan(
                {
                    **base,
                    "decision": "deny",
                    "reason": {
                        "code": "WORKSPACE_SCOPE_TOO_LARGE",
                        "message": "Shell 路径范围超过回执大小上限",
                    },
                }
            )
        fingerprint = hashlib.sha256(encoded).hexdigest()
        return Plan({**preview, "plan_id": fingerprint}, mounts)

    def file_scope(self, owner: str, *, project_id: str, agent_id: str, instance_id: str) -> dict:
        """返回文件工具使用的同一份当前工作目录与授权根。"""
        scope = self._runs.scope(owner, project_id, agent_id, instance_id)
        return {
            "cwd": str(scope.cwd),
            "read_roots": list(map(str, scope.read)),
            "write_roots": list(map(str, scope.write)),
            "revision": scope.revision,
        }

    def preview(
        self,
        owner: str,
        *,
        project_id: str,
        agent_id: str,
        instance_id: str,
        working_dir: str | None = None,
    ) -> dict:
        """返回预计挂载范围与计划标识，供审批和执行复核。"""
        return self._plan(owner, project_id, agent_id, instance_id, working_dir).view

    def file_write_plan(
        self, owner: str, *, project_id: str, agent_id: str, instance_id: str, arguments: dict
    ) -> ProviderResult:
        """生成 Room 审批所用的写入计划。"""
        return file_write(self._file_scope(owner, project_id, agent_id, instance_id), arguments)

    def file_write_execute(
        self,
        owner: str,
        *,
        project_id: str,
        agent_id: str,
        instance_id: str,
        arguments: dict,
        plan_id: str,
        expires_at: int,
    ) -> ProviderResult:
        """按批准计划写入，同步复核当前 Subject 授权。"""
        if not isinstance(plan_id, str) or len(plan_id) != 64 or type(expires_at) is not int:
            raise SubjectError("INVALID_ARGUMENT", "写入审批凭据无效")
        return file_write(
            self._file_scope(owner, project_id, agent_id, instance_id),
            arguments,
            approval=(plan_id, expires_at),
        )

    def _file_scope(
        self, owner: str, project: str, agent: str, instance: str
    ) -> WorkspaceFileScope:
        scope = self._runs.scope(owner, project, agent, instance)
        return WorkspaceFileScope(scope.cwd, scope.read, scope.write, scope.revision)

    async def stop(
        self, owner: str, *, project_id: str, agent_id: str, instance_id: str
    ) -> ProviderResult:
        """撤销运行绑定并收束其尚未结束的沙箱进程。"""
        stopped = self._runs.stop(
            owner, project_id=project_id, agent_id=agent_id, instance_id=instance_id
        )
        tasks = tuple(self._active.get((project_id, agent_id, instance_id), ()))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return ProviderResult(stopped.value, "EFFECT_OCCURRED")

    async def withdraw(self, arguments: dict) -> ProviderResult:
        """由受信 Init 回收已撤回进程的绑定，处理 Core 宿主先退出的情况。"""
        if not {"project_id", "agent_id", "instance_id"} <= arguments.keys():
            return ProviderResult({}, "NO_EFFECT")
        identity = {
            key: request_key(arguments[key]) for key in ("project_id", "agent_id", "instance_id")
        }
        owner = self._runs.owner_for(**identity)
        return await self.stop(owner, **identity) if owner else ProviderResult({}, "NO_EFFECT")

    async def execute(
        self,
        owner: str,
        *,
        project_id: str,
        agent_id: str,
        instance_id: str,
        call_id: str,
        plan_id: str,
        command: str,
        working_dir: str | None = None,
    ) -> ProviderResult:
        """复核批准时的范围，执行后按实际启动证据生成回执。"""
        request_key(call_id)
        text(command, 8192)
        if len(command.encode("utf-8")) > 8192:
            raise SubjectError("INVALID_ARGUMENT", "Shell 命令超过长度限制")
        plan = self._plan(owner, project_id, agent_id, instance_id, working_dir)
        view = plan.view
        receipt = {
            "project_id": project_id,
            "agent_id": agent_id,
            "instance_id": instance_id,
            "call_id": call_id,
            "backend": "bubblewrap",
            "started": False,
            "actual": None,
            "revision": view.get("revision"),
            "plan_id": view.get("plan_id"),
        }
        if not plan.mounts:
            return ProviderResult(
                {**receipt, "outcome": "denied", "reason": view["reason"]}, "NO_EFFECT"
            )
        if plan_id != view["plan_id"]:
            return ProviderResult(
                {
                    **receipt,
                    "outcome": "denied",
                    "reason": {
                        "code": "WORKSPACE_SCOPE_CHANGED",
                        "message": "执行范围已改变，请重新试算",
                    },
                },
                "NO_EFFECT",
            )
        key = project_id, agent_id, instance_id
        task = asyncio.current_task()
        assert task is not None
        active = self._active.setdefault(key, set())
        active.add(task)
        try:
            execution = await execute_linux_shell(
                command, plan.mounts, timeout=self._timeout, max_output_bytes=OUTPUT_LIMIT
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return ProviderResult(
                {
                    **receipt,
                    "outcome": "sandbox_failed",
                    "reason": {
                        "code": "SANDBOX_START_FAILED",
                        "message": str(exc),
                    },
                },
                "NO_EFFECT",
            )
        finally:
            active.discard(task)
            if not active:
                self._active.pop(key, None)
        if not execution.started:
            return ProviderResult(
                {
                    **receipt,
                    "outcome": "sandbox_failed",
                    "reason": {
                        "code": "SANDBOX_START_FAILED",
                        "message": execution.stderr,
                    },
                },
                "NO_EFFECT",
            )
        actual = {
            name: view[name]
            for name in (
                "cwd",
                "read_roots",
                "write_roots",
                "runtime_read_paths",
                "private_tmp",
                "network",
            )
        }
        outcome = (
            "timed_out"
            if execution.timed_out
            else ("completed" if execution.exit_code == 0 else "command_failed")
        )
        return ProviderResult(
            {
                **receipt,
                "started": True,
                "actual": actual,
                "outcome": outcome,
                "exit_code": execution.exit_code,
                "stdout": execution.stdout,
                "stderr": execution.stderr,
                "timed_out": execution.timed_out,
            },
            "EFFECT_OCCURRED",
        )
