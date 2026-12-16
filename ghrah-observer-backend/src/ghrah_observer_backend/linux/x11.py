# SPDX-License-Identifier: Apache-2.0
"""在独立进程、网络、文件系统与 X11 显示空间中运行已核定程序。"""

import asyncio
import os
import struct
from pathlib import Path

from ..desktop.display import Input

_CODES = {
    "Escape": 9,
    "Minus": 20,
    "Equal": 21,
    "Backspace": 22,
    "Tab": 23,
    "BracketLeft": 34,
    "BracketRight": 35,
    "Enter": 36,
    "ControlLeft": 37,
    "Semicolon": 47,
    "Quote": 48,
    "Backquote": 49,
    "ShiftLeft": 50,
    "Backslash": 51,
    "Comma": 59,
    "Period": 60,
    "Slash": 61,
    "ShiftRight": 62,
    "NumpadMultiply": 63,
    "AltLeft": 64,
    "Space": 65,
    "CapsLock": 66,
    "NumLock": 77,
    "NumpadSubtract": 82,
    "NumpadAdd": 86,
    "Numpad0": 90,
    "NumpadDecimal": 91,
    "F11": 95,
    "F12": 96,
    "NumpadEnter": 104,
    "ControlRight": 105,
    "NumpadDivide": 106,
    "AltRight": 108,
    "Home": 110,
    "ArrowUp": 111,
    "PageUp": 112,
    "ArrowLeft": 113,
    "ArrowRight": 114,
    "End": 115,
    "ArrowDown": 116,
    "PageDown": 117,
    "Insert": 118,
    "Delete": 119,
}
for _row, _start in (("QWERTYUIOP", 24), ("ASDFGHJKL", 38), ("ZXCVBNM", 52)):
    _CODES.update({"Key" + c: n for n, c in enumerate(_row, _start)})
for _i in range(1, 11):
    _CODES["Digit" + str(_i % 10)] = 9 + _i
    _CODES["F" + str(_i)] = 66 + _i
for _i in range(1, 10):
    _CODES["Numpad" + str(_i)] = 87 - ((_i - 1) // 3) * 4 + (_i - 1) % 3


def packet(key: int, event: Input) -> bytes:
    """只转换物理键、源坐标、鼠标和释放事件，控制指令不从 Web 透传。"""
    match event.kind:
        case "move":
            return struct.pack("!HBHH", key, 0, event.code, event.value)
        case "button":
            return struct.pack("!HBHH", key, 1, int(event.code) + 1, event.value)
        case "key":
            code = _CODES.get(str(event.code))
            return struct.pack("!HBHH", key, 2, code, event.value) if code else b""
        case "pause":
            return struct.pack("!HBHH", key, 4, 0, event.value)
        case "release":
            return struct.pack("!HBHH", key, 3, 0, 0)
        case _:
            return b""


async def spawn(bridge: Path, xvfb: Path, command: tuple[str, ...]) -> asyncio.subprocess.Process:
    """只读运行库和字体，使用临时 HOME、软件 OpenGL 和私有 Xvfb。"""
    args = [
        "/usr/bin/bwrap",
        "--unshare-all",
        "--unshare-user",
        "--die-with-parent",
        "--new-session",
        "--disable-userns",
        "--clearenv",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "536870912",
        "--tmpfs",
        "/tmp",
        "--dir",
        "/tmp/home",
        "--perms",
        "0700",
        "--dir",
        "/tmp/run",
        "--perms",
        "1777",
        "--dir",
        "/tmp/.X11-unix",
    ]
    for path in (
        "/etc/fonts",
        "/etc/ld.so.cache",
        "/opt/rocm/lib",
        "/opt/intel/oneapi/compiler/latest/lib",
    ):
        if os.path.exists(path):
            args.extend(("--ro-bind", path, path))
    args.extend(("--ro-bind", str(xvfb), "/opt/Xvfb", "--ro-bind", str(bridge), "/opt/bridge"))
    env = {
        "PATH": "/usr/bin",
        "LANG": "C.UTF-8",
        "HOME": "/tmp/home",
        "TMPDIR": "/tmp",
        "XDG_RUNTIME_DIR": "/tmp/run",
        "DISPLAY": ":91",
        "LIBGL_ALWAYS_SOFTWARE": "1",
        "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json",
        "__GLX_VENDOR_LIBRARY_NAME": "mesa",
        "LP_NUM_THREADS": "5",
        "OMP_NUM_THREADS": "4",
    }
    for name, value in env.items():
        args.extend(("--setenv", name, value))
    return await asyncio.create_subprocess_exec(
        *args,
        "--chdir",
        "/tmp/home",
        "/opt/bridge",
        *command,
        env={"PATH": "/usr/bin"},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )


async def stop(process: asyncio.subprocess.Process) -> None:
    """关闭输入，排空显示管道，等待 Bubblewrap 回收整个私有会话。"""
    if process.stdin:
        process.stdin.close()
    try:
        async with asyncio.timeout(3):
            if process.stdout:
                while await process.stdout.read(65536):
                    pass
            await process.wait()
    except TimeoutError:
        if process.returncode is None:
            process.kill()
        await process.wait()
