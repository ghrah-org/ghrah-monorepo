# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""受管工作进程的日志继承父会话，同时不污染生命周期控制 stdout。"""

import os
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows 受管启动路径")


def test_bootstrap_worker_inherits_stderr_but_not_stdout(capfd):
    import msvcrt

    from ghrah_kernel.windows_process import WindowsProcess, python_command

    env = dict(os.environ)
    script = (
        "import sys; "
        "print('worker-stdout', flush=True); "
        "print('worker-stderr', file=sys.stderr, flush=True)"
    )
    command = python_command(["-c", script], env)
    with WindowsProcess(command, env, msvcrt.get_osfhandle(0), bootstrap=True) as process:
        deadline = time.monotonic() + 5
        while process.returncode is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert process.returncode == 0
    captured = capfd.readouterr()
    assert "worker-stderr" in captured.err
    assert "worker-stdout" not in captured.err
    assert "worker-stdout" not in captured.out
