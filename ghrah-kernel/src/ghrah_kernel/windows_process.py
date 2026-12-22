# SPDX-License-Identifier: Apache-2.0

"""在 Windows Job 中启动并回收受管进程。"""

import _winapi
import asyncio
import ctypes
import msvcrt
import os
import subprocess
import sys
import threading
from contextlib import ExitStack
from ctypes import wintypes

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_launch_lock = threading.Lock()
_CREATE_SUSPENDED = 4
_KILL_ON_JOB_CLOSE = 0x2000


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("per_process_time", ctypes.c_int64),
        ("per_job_time", ctypes.c_int64),
        ("flags", wintypes.DWORD),
        ("min_working_set", ctypes.c_size_t),
        ("max_working_set", ctypes.c_size_t),
        ("active_processes", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
    ]


class _JobLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits),
        ("io", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    ]


_kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
_kernel.CreateJobObjectW.restype = wintypes.HANDLE
_kernel.SetInformationJobObject.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    wintypes.LPVOID,
    wintypes.DWORD,
]
_kernel.SetInformationJobObject.restype = wintypes.BOOL
_kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_kernel.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel.ResumeThread.argtypes = [wintypes.HANDLE]
_kernel.ResumeThread.restype = wintypes.DWORD
_kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel.TerminateJobObject.restype = wintypes.BOOL


def python_command(arguments: list[str], environment: dict[str, str]) -> list[str]:
    """直接运行当前环境的基础解释器，避免 Windows 启动器转交进程身份。"""
    environment["__PYVENV_LAUNCHER__"] = sys.executable
    return [sys._base_executable, *arguments]


def _spawn(command: list[str], environment: dict[str, str], inherited: int, *, bootstrap: bool):
    with _launch_lock, ExitStack() as resources:
        handles = [inherited]
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
        if bootstrap:
            # 服务 stdout 不能混入 Init 生命周期的控制协议；stderr 继承受管内核
            # 的会话日志句柄，让各工作进程的日志实时出现在终端。
            output = resources.enter_context(open(os.devnull, "wb"))
            output_handle = msvcrt.get_osfhandle(output.fileno())
            stderr_handle = None
            if sys.stderr is not None:
                try:
                    stderr_handle = msvcrt.get_osfhandle(sys.stderr.fileno())
                except OSError, ValueError:
                    stderr_handle = None
            startup.dwFlags = subprocess.STARTF_USESTDHANDLES
            startup.hStdInput = inherited
            startup.hStdOutput = output_handle
            startup.hStdError = stderr_handle if stderr_handle is not None else output_handle
            handles.append(output_handle)
            if stderr_handle is not None and stderr_handle != inherited:
                handles.append(stderr_handle)
        for handle in handles:
            os.set_handle_inheritable(handle, True)
            resources.callback(os.set_handle_inheritable, handle, False)
        return _winapi.CreateProcess(
            command[0],
            subprocess.list2cmdline(command),
            None,
            None,
            True,
            _CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP,
            environment,
            None,
            startup,
        )


class WindowsProcess:
    """持有受管进程与独立 Job，归属建立成功后才恢复执行。"""

    def __init__(
        self,
        command: list[str],
        environment: dict[str, str],
        inherited: int,
        *,
        bootstrap: bool = False,
    ) -> None:
        self._exit_code: int | None = None
        self._job = _kernel.CreateJobObjectW(None, None)
        if not self._job:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _JobLimits()
        limits.basic.flags = _KILL_ON_JOB_CLOSE
        try:
            if not _kernel.SetInformationJobObject(
                self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            process, thread, self.pid, _ = _spawn(
                command, environment, inherited, bootstrap=bootstrap
            )
            self._process = process
            try:
                if not _kernel.AssignProcessToJobObject(self._job, process):
                    raise ctypes.WinError(ctypes.get_last_error())
                if _kernel.ResumeThread(thread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
            except BaseException:
                try:
                    # 绑定失败时进程尚未进 Job，须直接回收暂停的进程。
                    _winapi.TerminateProcess(process, 1)
                    _winapi.WaitForSingleObject(process, 2000)
                finally:
                    _winapi.CloseHandle(process)
                raise
            finally:
                _winapi.CloseHandle(thread)
        except BaseException:
            _winapi.CloseHandle(self._job)
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def duplicate_mapping(self, handle: int, access: int) -> int:
        """向已受监督的精确进程对象复制不可继承的映射句柄。"""
        if self._job is None or self.returncode is not None:
            raise ProcessLookupError("映射接收进程已退出")
        return _winapi.DuplicateHandle(
            _winapi.GetCurrentProcess(), handle, self._process, access, False, 0
        )

    def close(self) -> None:
        """关闭 Job，回收域内仍存活的进程并释放观察句柄。"""
        if self._job is None:
            return
        try:
            _winapi.CloseHandle(self._job)
            if _winapi.WaitForSingleObject(self._process, 2000) == _winapi.WAIT_OBJECT_0:
                self._exit_code = _winapi.GetExitCodeProcess(self._process)
        finally:
            self._job = None
            _winapi.CloseHandle(self._process)

    @property
    def returncode(self) -> int | None:
        """读取已退出进程的实际退出码。"""
        if self._job is None:
            return self._exit_code
        if _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_TIMEOUT:
            return None
        return _winapi.GetExitCodeProcess(self._process)

    async def wait(self) -> int:
        """等待进程退出，并允许取消当前等待者。"""
        while (code := self.returncode) is None:
            await asyncio.sleep(0.02)
        return code

    def kill(self) -> None:
        """强制结束该域的整个进程树。"""
        if self._job is not None and not _kernel.TerminateJobObject(self._job, 1):
            raise ctypes.WinError(ctypes.get_last_error())
