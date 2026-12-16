# SPDX-License-Identifier: Apache-2.0
"""由宿主显式启用的 Blender 临时场景。浏览器不能指定程序、参数或文件。"""

import os
import sys
from functools import partial
from pathlib import Path

from ..desktop.adapter import Adapters
from .bridge import run

_COMMAND = (
    "/usr/bin/blender",
    "--factory-startup",
    "--offline-mode",
    "--disable-autoexec",
    "--gpu-backend",
    "opengl",
    "-noaudio",
    "--no-window-frame",
    "-p",
    "0",
    "0",
    "1280",
    "800",
    "--python-expr",
    "import bpy; bpy.context.preferences.view.show_splash=False; "
    "s=bpy.context.scene; s.render.engine='CYCLES'; s.cycles.samples=4; "
    "s.cycles.use_denoising=False",
)


def programs(settings: object) -> Adapters:
    """仅在 Linux 上接受管理员配置的绝对可执行路径，缺省不启动图形组件。"""
    if settings is None:
        return {}
    if (
        sys.platform != "linux"
        or not isinstance(settings, dict)
        or set(settings) != {"bridge", "xvfb"}
    ):
        raise ValueError("desktop_blender 需要 Linux 和 bridge、xvfb 两个绝对路径")
    paths = []
    for value in (settings["bridge"], settings["xvfb"], _COMMAND[0], "/usr/bin/bwrap"):
        if (
            not isinstance(value, str)
            or not Path(value).is_absolute()
            or not Path(value).is_file()
            or not os.access(value, os.X_OK)
        ):
            raise ValueError(f"缺少可执行的 Blender 图形依赖 {value!r}")
        paths.append(Path(value).resolve(strict=True))
    return {"Blender": partial(run, executable=paths[0], xvfb=paths[1], program=_COMMAND)}
