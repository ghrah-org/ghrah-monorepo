"""Workspace 试算与 Linux Shell 执行共用的路径和回执。"""

import asyncio
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from time import time

from ghrah_kernel.provider import ProviderFault, ProviderResult

from .fs_tools import WorkspaceFileScope, read
from .linux_sandbox import (
    MountChangedError,
    Mounts,
    backend_available,
    execute_linux_shell,
    prepare_mounts,
)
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
    directory_ids: dict[Path, tuple[int, int]] | None = None


def _command(value: str) -> str:
    text(value, 8192)
    if len(value.encode("utf-8")) > 8192:
        raise SubjectError("INVALID_ARGUMENT", "Shell 命令超过长度限制")
    return value


def _shell_denied(receipt: dict, code: str, message: str, *, managed: bool) -> ProviderResult:
    if managed:
        raise ProviderFault(code, message, effect="NO_EFFECT")
    return ProviderResult(
        {**receipt, "outcome": "denied", "reason": {"code": code, "message": message}}, "NO_EFFECT"
    )


def shell_result(command: str, result: dict) -> dict:
    """投影 Shell 输出和 Subject 的实际执行证据。"""
    return {
        "exit_code": result.get("exit_code", -1),
        "stdout": result.get("stdout", ""),
        "stderr": result.get("stderr", result.get("reason", {}).get("message", "")),
        "timed_out": result.get("timed_out", False),
        "command": command,
        "working_dir": (result.get("actual") or {}).get("cwd", ""),
        "receipt": {
            key: value
            for key, value in result.items()
            if key
            not in {
                "exit_code",
                "stdout",
                "stderr",
                "timed_out",
            }
        },
    }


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
        self,
        owner: str,
        project: str,
        agent: str,
        instance: str,
        working_dir: str | None,
        *,
        command: str | None = None,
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
            directory_ids = mounts.directory_identities() if command is not None else None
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
        evidence = preview
        if command is not None:
            assert directory_ids is not None
            # 新运行仍须通过归属校验。原批准绑定命令和实际路径计划，可跨重启复核。
            evidence = {key: value for key, value in preview.items() if key != "instance_id"} | {
                "command_sha256": hashlib.sha256(command.encode()).hexdigest(),
                "directory_ids": {str(path): identity for path, identity in directory_ids.items()},
                "runtime_mounts": mounts.runtime,
                "version": 1,
            }
        encoded = json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()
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
        return Plan({**preview, "plan_id": fingerprint}, mounts, directory_ids)

    def file_scope(self, owner: str, *, project_id: str, agent_id: str, instance_id: str) -> dict:
        """返回文件工具使用的同一份当前工作目录与授权根。"""
        scope = self._runs.scope(owner, project_id, agent_id, instance_id)
        return {
            "cwd": str(scope.cwd),
            "read_roots": list(map(str, scope.read)),
            "write_roots": list(map(str, scope.write)),
            "revision": scope.revision,
        }

    def tool_identity(self, owner: str, agent: str, instance: str) -> dict[str, str]:
        """读取当前运行的项目和精确实例，供登记工具共用。"""
        return {
            "project_id": self._runs.project_for(owner, agent, instance),
            "agent_id": agent,
            "instance_id": instance,
        }

    def read_file_tool(
        self, owner: str, *, agent: str, instance: str, member: str, arguments: dict
    ) -> dict:
        """在持有当前工作区授权的 Subject 进程内完成只读文件操作。"""
        project = self._runs.project_for(owner, agent, instance)
        return read(self._file_scope(owner, project, agent, instance), member, arguments)

    def preview(
        self,
        owner: str,
        *,
        project_id: str,
        agent_id: str,
        instance_id: str,
        working_dir: str | None = None,
        command: str | None = None,
    ) -> dict:
        """返回预计挂载范围与计划标识，供审批和执行复核。"""
        if command is not None:
            _command(command)
        return self._plan(
            owner, project_id, agent_id, instance_id, working_dir, command=command
        ).view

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
        expires_at: int | None = None,
    ) -> ProviderResult:
        """复核批准时的范围，执行后按实际启动证据生成回执。"""
        request_key(call_id)
        _command(command)
        managed = expires_at is not None
        if managed and (type(expires_at) is not int or not isinstance(plan_id, str)):
            raise SubjectError("INVALID_ARGUMENT", "Shell 审批凭据无效")
        plan = self._plan(
            owner,
            project_id,
            agent_id,
            instance_id,
            working_dir,
            command=command if managed else None,
        )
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
            return _shell_denied(
                receipt, view["reason"]["code"], view["reason"]["message"], managed=managed
            )
        if plan_id != view["plan_id"]:
            return _shell_denied(
                receipt,
                "WORKSPACE_PLAN_CHANGED" if managed else "WORKSPACE_SCOPE_CHANGED",
                "执行范围已改变，请重新试算",
                managed=managed,
            )
        if managed and expires_at <= time():
            raise ProviderFault("APPROVAL_EXPIRED", "Shell 审批已经到期", effect="NO_EFFECT")
        key = project_id, agent_id, instance_id
        task = asyncio.current_task()
        assert task is not None
        active = self._active.setdefault(key, set())
        active.add(task)
        try:
            execution = await execute_linux_shell(
                command,
                plan.mounts,
                timeout=self._timeout,
                max_output_bytes=OUTPUT_LIMIT,
                expected_dirs=plan.directory_ids,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            if managed:
                if isinstance(exc, MountChangedError):
                    raise ProviderFault(
                        "WORKSPACE_PLAN_CHANGED", str(exc), effect="NO_EFFECT"
                    ) from exc
                raise ProviderFault("TOOL_EFFECT_UNKNOWN", "未能确认 Shell 执行结果") from exc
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
            if managed:
                raise ProviderFault("SANDBOX_START_FAILED", execution.stderr, effect="NO_EFFECT")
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
