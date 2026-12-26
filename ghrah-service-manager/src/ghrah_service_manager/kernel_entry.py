# SPDX-License-Identifier: Apache-2.0
"""由运行计划核验后交给 Init 的内核入口，独立于受管服务及其配置。"""

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


@dataclass(frozen=True, slots=True)
class PythonKernelEntry:
    """记录锁定的 wheel 及其版本。模块运行在管理器已核验的 Python 环境中。"""

    path: Path
    version: str
    kind: Literal["python-module"] = field(default="python-module", init=False)
    package: str = field(default="ghrah-kernel", init=False)
    module: str = field(default="ghrah_kernel", init=False)
    interpreter: str = field(default_factory=lambda: sys.executable, init=False)

    def __post_init__(self) -> None:
        if (
            not self.path.is_absolute()
            or not isinstance(self.version, str)
            or not self.version
            or not Path(self.interpreter).is_absolute()
        ):
            raise ValueError("内核入口需要本地绝对路径、制品版本和当前解释器")


@dataclass(frozen=True, slots=True)
class NativeKernelEntry:
    """已核验的代内原生入口，不能从环境或服务配置覆盖。"""

    path: Path
    version: str
    sha256: str
    distribution_id: str
    kind: Literal["executable"] = field(default="executable", init=False)
    package: str = field(default="ghrah-kernel-rs", init=False)


type KernelEntry = PythonKernelEntry | NativeKernelEntry
