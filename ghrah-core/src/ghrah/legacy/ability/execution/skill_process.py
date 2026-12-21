"""以受信脚本的声明源运行有资源上限的 JSON 子进程。"""

import asyncio
import json
import os
import signal
import sys
from contextlib import suppress
from tempfile import TemporaryDirectory

from ghrah.legacy.ability.execution.invocation import HostInvocation
from ghrah.legacy.ability.records import (
    MAX_TOOL_BYTES,
    JsonValue,
    encode_tool_json,
)
from ghrah.legacy.errors import CoreError

_MAX_SOURCE_BYTES = 256 * 1024
_TIMEOUT_SECONDS = 8
_PROGRAM = """\
import io
import json
import resource
import sys

for limit, ceiling in (
    (resource.RLIMIT_CPU, 3),
    (resource.RLIMIT_AS, 256 * 1024 * 1024),
    (resource.RLIMIT_FSIZE, 1024 * 1024),
    (resource.RLIMIT_NOFILE, 32),
    (resource.RLIMIT_NPROC, 0),
    (resource.RLIMIT_CORE, 0),
):
    _, maximum = resource.getrlimit(limit)
    bound = ceiling if maximum < 0 else min(ceiling, maximum)
    resource.setrlimit(limit, (bound, bound))

request = json.load(sys.stdin)
sys.stdin = io.StringIO(json.dumps(request["request"], ensure_ascii=False))
exec(compile(request["source"], "<skill-script>", "exec"), {"__name__": "__main__"})
"""


async def run_script_process(
    source: bytes, arguments: dict[str, JsonValue], invocation: HostInvocation
) -> JsonValue:
    """发送一个 JSON 对象，收取一个有界的 JSON 对象并回收进程。"""
    if os.name != "posix":
        raise CoreError("TOOL_UNAVAILABLE", "当前发行环境没有 Skill 脚本进程宿主")
    if len(source) > _MAX_SOURCE_BYTES:
        raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "Skill 脚本超过源码上限")
    try:
        payload = json.dumps(
            {
                "source": source.decode("utf-8"),
                "request": {
                    "protocol": "ghrah.skill-script.request.v1",
                    "tool_call_id": invocation.call_id,
                    "arguments": arguments,
                },
            },
            allow_nan=False,
        ).encode("utf-8")
    except (UnicodeError, ValueError) as exc:
        raise CoreError("INVALID_TOOL_ARGUMENTS", "Skill 脚本输入无效") from exc
    invocation.authorize()
    with TemporaryDirectory(prefix="ghrah-skill-") as directory:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-S",
            "-c",
            _PROGRAM,
            cwd=directory,
            env={"LANG": "C.UTF-8"},
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                invocation.authorize()
                raw = await _exchange(child, payload)
        except TimeoutError:
            raise CoreError(
                "TOOL_TIMEOUT", "Skill 脚本超过墙钟时间上限", effect_unknown=True
            ) from None
        finally:
            if child.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                assert child.stdout is not None
                await child.stdout.read()
                await child.wait()
    if child.returncode != 0:
        raise CoreError("TOOL_FAILED", "Skill 脚本进程未成功完成", effect_unknown=True)
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise CoreError(
            "INVALID_TOOL_OUTPUT", "Skill 脚本结果必须是 JSON 对象", effect_unknown=True
        ) from exc
    if not isinstance(value, dict):
        raise CoreError(
            "INVALID_TOOL_OUTPUT", "Skill 脚本结果必须是 JSON 对象", effect_unknown=True
        )
    try:
        return json.loads(encode_tool_json(value))
    except CoreError as exc:
        raise CoreError(exc.code, str(exc), effect_unknown=True) from exc


async def _exchange(child: asyncio.subprocess.Process, payload: bytes) -> bytes:
    assert child.stdin is not None and child.stdout is not None
    child.stdin.write(payload)
    with suppress(BrokenPipeError, ConnectionResetError):
        await child.stdin.drain()
    child.stdin.close()
    try:
        raw = await child.stdout.readexactly(MAX_TOOL_BYTES + 1)
    except asyncio.IncompleteReadError as exc:
        raw = exc.partial
    if len(raw) > MAX_TOOL_BYTES:
        raise CoreError("TOOL_PAYLOAD_TOO_LARGE", "Skill 脚本结果超过大小上限", effect_unknown=True)
    await child.wait()
    return raw
