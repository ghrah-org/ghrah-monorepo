# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""验证 Linux Shell 的实际隔离以及不可用时的执行行为。"""

from __future__ import annotations

import asyncio
import shlex
import sys
from pathlib import Path

import pytest

from ghrah.subject.sandbox import linux

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux Bubblewrap only")


async def test_missing_bubblewrap_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linux.shutil, "which", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="requires Bubblewrap"):
        await linux.execute_linux_shell(
            "touch ran", str(tmp_path), (str(tmp_path),), (), timeout=2, max_output_bytes=1024
        )
    assert not (tmp_path / "ran").exists()


def test_mounts_require_authorized_cwd_and_exclude_protected_paths(tmp_path: Path) -> None:
    workspace = tmp_path / "work"
    workspace.mkdir()
    private = workspace / "private"
    private.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(workspace, target_is_directory=True)

    with pytest.raises(ValueError, match="outside its read roots"):
        linux._mount_roots(str(tmp_path), (str(workspace),), ())
    with pytest.raises(ValueError, match="overlaps an excluded path"):
        linux._mount_roots(str(workspace), (str(workspace),), (str(private),))
    with pytest.raises(ValueError, match="reserved mount"):
        linux._mount_roots(str(workspace), ("/",), ())
    with pytest.raises(ValueError, match="canonical"):
        linux._mount_roots(str(workspace), (str(alias),), ())

    with pytest.raises(ValueError, match="outside its read roots"):
        linux._mount_roots(str(private), (), (), (str(workspace),))

    assert linux._mount_roots(str(workspace), (str(private), str(workspace)), ()) == (
        workspace,
        [workspace],
    )


async def test_bubblewrap_filesystem_processes_and_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "work"
    workspace.mkdir()
    secret = tmp_path / "outside"
    secret.write_text("hidden")
    (workspace / "input").write_text("visible\n")
    (workspace / "link").symlink_to(secret)
    monkeypatch.setenv("GHRAH_TEST_INHERITED_SECRET", "secret")

    async def run(command: str, timeout: float = 5) -> linux.ShellExecution:
        return await linux.execute_linux_shell(
            command, str(workspace), (str(workspace),), (), timeout=timeout, max_output_bytes=1024
        )

    try:
        ready = await run("printf 'ready'")
    except RuntimeError as exc:
        # 不跳过参数、挂载和启动命令自身的配置错误。
        if any(
            reason in str(exc)
            for reason in (
                "requires Bubblewrap",
                "requires libseccomp",
                "loopback: Failed to create NETLINK_ROUTE socket",
                "No permissions to create a new namespace",
                "Creating new namespace failed: Operation not permitted",
            )
        ):
            with pytest.raises(RuntimeError, match="Linux sandbox"):
                await run("touch ran")
            assert not (workspace / "ran").exists()
            pytest.skip(str(exc))
        raise
    assert ready.stdout == "ready"
    result = await run(
        "cat input | cat >/tmp/sample && cat /tmp/sample "
        '&& test -z "${GHRAH_TEST_INHERITED_SECRET:-}" '
        "&& ! touch written && ! /bin/sh -c 'echo child >child' "
        f"&& ! cat {shlex.quote(str(secret))} && ! cat link "
        "&& ! touch /written && ! touch /dev/written"
    )
    assert result.success, result
    assert result.stdout == "visible\n"
    assert not (workspace / "written").exists()
    assert not (workspace / "child").exists()
    assert (await run("test ! -e /tmp/sample")).success
    assert (await run("echo 'bwrap: fake setup error' >&2; exit 7")).exit_code == 7

    if Path("/usr/bin/python3").exists():
        descriptors = await run(
            "/usr/bin/python3 -c \"import os; print(sorted(os.listdir('/proc/self/fd')))\""
        )
        assert descriptors.stdout.strip() == "['0', '1', '2', '3']"

        result = await run(
            '/usr/bin/python3 -c "import socket; socket.socketpair(); '
            'socket.socket(socket.AF_UNIX)"'
        )
        assert result.exit_code == 1 and "PermissionError" in result.stderr
        datagram = await run(
            '/usr/bin/python3 -c "import socket; socket.socketpair(type=socket.SOCK_DGRAM)"'
        )
        assert datagram.exit_code == 1 and "PermissionError" in datagram.stderr

    truncated = await run("yes x | head -c 80000")
    assert truncated.stdout.endswith("[truncated at 1024 bytes]")

    async with asyncio.timeout(5):
        assert (await run("sleep 60 & wait", timeout=0.25)).timed_out
        running = asyncio.create_task(run("sleep 60 & wait", timeout=60))
        await asyncio.sleep(0.25)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
