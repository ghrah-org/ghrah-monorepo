"""仅供集成测试的 Subject 入口，在同一进程接入独立只读宿主。"""

import asyncio
import json
import os
from pathlib import Path

from ghrah.legacy.ability.host import HostCall, HostOffer
from ghrah.legacy.ability.records import ToolRef
from ghrah_subject.__main__ import run
from ghrah_subject.ability_hosts import CONTRACT, HostRegistration, SubjectHosts

FIRST = ToolRef("demo.notes", "0.1.0", "title")
SECOND = ToolRef("demo.notes", "0.1.0", "count")


class NotesHost:
    """不依赖 Project 或目录挂载的独立测试宿主。"""

    def __init__(self) -> None:
        self.refs = (FIRST,)

    def describe(self) -> HostOffer:
        """当前可提供的笔记操作。"""
        return HostOffer(CONTRACT, self.refs)

    async def invoke(self, call: HostCall) -> dict:
        """返回实际执行者和精确成员，便于从 Room 核对。"""
        call.authorize()
        assert call.ref in self.refs and call.approval is None
        return {"pid": os.getpid(), "member": call.ref.member}


async def manage(hosts: SubjectHosts) -> None:
    """按测试进程发出的本地信号变更供给，正式发行版不装配此入口。"""
    root = Path(__file__).parent
    host = NotesHost()
    item = HostRegistration(host)
    for step in ("attach", "expand", "shrink", "withdraw"):
        while not (root / step).exists():
            await asyncio.sleep(0.02)
        if step == "attach":
            result = await hosts.register(item)
        elif step == "withdraw":
            result = await hosts.withdraw(item)
        else:
            host.refs = (FIRST, SECOND) if step == "expand" else (SECOND,)
            result = await hosts.update(item)
        temp = root / "receipt.tmp"
        temp.write_text(json.dumps(result.value))
        temp.replace(root / f"{step}.json")


if __name__ == "__main__":
    asyncio.run(run(manage_hosts=manage))
