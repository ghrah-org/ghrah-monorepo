"""独立服务持有 v2 定义及实现，向已启动的 Core 登记并发布。"""

import asyncio
import json
import os
import sqlite3
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
from time import time
from uuid import uuid4

from ghrah.executor_registry import ACTION, DECLARE, EXECUTE, PLAN
from ghrah.legacy.ability.host import HostCall, HostOffer
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.tool_approval import ApprovedPlan, DirectPlan
from ghrah_kernel.client import RemoteError
from ghrah_kernel.context import ProviderContext
from ghrah_kernel.integration.identity import StaticIdentityConfig, Subject
from ghrah_kernel.provider import Provider, ProviderFault, ProviderResult
from ghrah_kernel.worker import connect_worker

CONTRACT = "demo.metrics/v1"
REF = ToolRef("lab.metrics", "1.0.0", "measure")
MEASURE = ToolRef(REF.package, "1.1.0", "measure")
SAVE = ToolRef(REF.package, MEASURE.version, "save")
SCHEMES = [
    {"name": "metrics", "contract": CONTRACT, "actions": [EXECUTE]},
    {
        "name": "lifecycle",
        "contract": "ghrah.service-lifecycle/v1",
        "actions": ["publish_executor"],
    },
]


def definition() -> dict:
    """完整定义只由外部进程提供。path 是成员元数据，Core 不读取脚本。"""
    return {
        "format": "ghrah.ability-definition",
        "schema_version": "2",
        "identity": {"namespace": "lab", "name": "metrics", "version": REF.version},
        "title": "文本度量",
        "description": "统计文本长度",
        "members": [
            {
                "namespace": "lab",
                "name": "metrics",
                "member": "lab.metrics.measure",
                "type": "operation",
                "version": REF.version,
                "ability_type": "external",
                "data": {
                    "title": "计数",
                    "description": "返回指定文本的字符数",
                    "path": "lab/metrics/1.0.0/operations/measure.py",
                    "input_schema": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}},
                        "required": ["text"],
                        "additionalProperties": False,
                    },
                    "output_schema": {
                        "type": "object",
                        "properties": {"length": {"type": "integer"}, "pid": {"type": "integer"}},
                        "required": ["length", "pid"],
                        "additionalProperties": False,
                    },
                    "execution": {
                        "mode": "request",
                        "timeout_ms": 3000,
                        "cancellation": "cooperative",
                        "on_revoke": "drain",
                        "retry": "never",
                    },
                },
            }
        ],
    }


class MetricsHost:
    """通过 Kernel 交付只读操作，无需在 Core 安装实现模块。"""

    def definition(self) -> dict:
        """交付当前服务拥有的完整定义。"""
        return definition()

    def describe(self) -> HostOffer:
        """返回提供的精确引用。"""
        return HostOffer(CONTRACT, (REF,))

    async def invoke(self, call: HostCall) -> dict:
        """仅在服务进程内执行并返回进程号。"""
        call.authorize()
        return {"length": len(call.arguments["text"]), "pid": os.getpid()}


class RecordingMetricsHost(MetricsHost):
    """为每个 Room 中的 Agent 独立存一条记录，首次新建，覆盖需本室确认。"""

    def __init__(self, database: str) -> None:
        self.database = database
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS records (room TEXT, agent TEXT, version TEXT,"
                " text TEXT, writes INTEGER, PRIMARY KEY(room, agent))"
            )

    def definition(self) -> dict:
        """合并只读度量和有副作用的保存操作。"""
        data = definition()
        data["identity"]["version"] = SAVE.version
        read = data["members"][0]
        read["version"] = SAVE.version
        read["data"]["path"] = "lab/metrics/1.1.0/operations/measure.py"
        save = deepcopy(read)
        save["member"] = "lab.metrics.save"
        save["data"].update(
            title="保存",
            description="保存本室统计记录",
            effects=["notes:write"],
            path="lab/metrics/1.1.0/operations/save.py",
        )
        data["members"].append(save)
        return data

    def describe(self) -> HostOffer:
        """完整发布同包中的两个成员。"""
        return HostOffer(CONTRACT, (MEASURE, SAVE))

    def plan(self, call: HostCall, db: sqlite3.Connection) -> dict:
        """只读取原记录，冻结作用域、目标状态和业务参数。"""
        call.authorize()
        assert call.ref == SAVE and call.arguments.keys() == {"text"}
        key = (call.address.room_id, call.address.agent_id)
        if not key[0] or call.arguments["text"] == "blocked":
            return {"decision": "DENY", "reason": "此记录禁止写入", "requestable": False}
        previous = db.execute(
            "SELECT version, text FROM records WHERE room=? AND agent=?", key
        ).fetchone()
        identity = [self.database, key, previous, call.arguments]
        plan_id = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        if previous is None:
            return {"decision": "ALLOW", "plan_id": plan_id}
        return {
            "decision": "DENY",
            "requestable": True,
            "reason": "覆盖已有记录需要确认",
            "plan": {
                "plan_id": plan_id,
                "target": f"本室统计记录 / {call.address.agent_id}",
                "impact": f"覆盖为 {call.arguments['text']}",
            },
        }

    async def invoke(self, call: HostCall) -> dict:
        """持有写事务重新裁定，拒绝过期、计划改变或错误的许可类型。"""
        if call.ref == MEASURE:
            return await super().invoke(call)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            ruling = self.plan(call, db)
            approval = call.approval
            if isinstance(approval, DirectPlan):
                valid = ruling.get("plan_id") == approval.plan_id
            else:
                valid = (
                    isinstance(approval, ApprovedPlan)
                    and approval.expires_at > time()
                    and ruling.get("plan", {}).get("plan_id") == approval.plan_id
                )
            if not valid:
                raise ProviderFault("ACCESS_DENIED", "没有有效许可", effect="NO_EFFECT")
            db.execute(
                "INSERT INTO records VALUES(?,?,?,?,1) ON CONFLICT(room, agent) DO UPDATE SET "
                "text=excluded.text, version=excluded.version, writes=writes+1",
                (call.address.room_id, call.address.agent_id, uuid4().hex, call.arguments["text"]),
            )
        if call.arguments["text"] == "lost":
            raise ProviderFault("TOOL_FAILED", "落库后未返回结果", effect="EFFECT_OCCURRED")
        return await super().invoke(call)


async def run() -> None:
    """响应管理器生命周期，登记成功才发布执行器。"""
    async with connect_worker() as worker:
        config = worker.configuration
        identities = StaticIdentityConfig.from_dict(config["identities"])
        core = Subject("ghrah", config["executor_target"], "service").ref
        host = (
            RecordingMetricsHost(config["records_db"]) if "records_db" in config else MetricsHost()
        )
        schemes = deepcopy(SCHEMES)
        actions = schemes[0]["actions"]
        if isinstance(host, RecordingMetricsHost):
            actions.append(PLAN)
        domain = None

        def open_metrics(context: ProviderContext, path: str) -> dict:
            if path != "/" or context.principal != core:
                raise ProviderFault("ACCESS_DENIED", "需要 Core 调用", effect="NO_EFFECT")
            return {
                "result": "opened",
                "provider_object_id": "metrics",
                "actions": actions,
                "grant": identities.grant(core, "system", config["service_id"]),
            }

        async def publish() -> ProviderResult:
            nonlocal domain
            offer = host.describe()
            port = await worker.caller.open_receipt(
                "/scheme/ability/default", actions=[DECLARE, ACTION]
            )
            handle = port["handle_id"]
            try:
                payload = {"contract": offer.contract, "definition": host.definition()}
                result = await worker.caller.call(handle, DECLARE, payload)
                assert (result["package"], result["version"]) == (
                    REF.package,
                    offer.refs[0].version,
                )
                assert await worker.caller.call(handle, DECLARE, payload) == {
                    **result,
                    "changed": False,
                }
                bad = {**payload, "definition": {**host.definition(), "title": "修改已有版本"}}
                try:
                    await worker.caller.call(handle, DECLARE, bad)
                except RemoteError as exc:
                    assert exc.code == "ABILITY_VERSION_CONFLICT"
                else:
                    raise AssertionError("同版本异内容被接受")
                published = await worker.caller.call(
                    handle,
                    ACTION,
                    {
                        "contract": offer.contract,
                        "expected_revision": 0,
                        "refs": [asdict(ref) for ref in offer.refs],
                    },
                )
                assert published["revision"] == 1
                domain = port["domain_id"]
                return ProviderResult(published, "NO_EFFECT")
            finally:
                await worker.caller.close(handle)

        async def invoke(context: ProviderContext, action: str, args: dict) -> ProviderResult:
            if action == "publish_executor":
                if context.principal != config["administrator"]:
                    raise ProviderFault("ACCESS_DENIED", "需要管理器", effect="NO_EFFECT")
                return await publish()

            def authorize() -> None:
                if (
                    context.principal != core
                    or domain is None
                    or context.caller_domain_id != domain
                    or action not in actions
                    or args["ref"] not in [asdict(ref) for ref in host.describe().refs]
                ):
                    raise ProviderFault("ACCESS_DENIED", "调用域或成员无效", effect="NO_EFFECT")

            authorize()
            approval = None
            if "approval" in args:
                approval = ApprovedPlan(**args["approval"])
            elif "direct_plan" in args:
                approval = DirectPlan(args["direct_plan"])
            call = HostCall(
                ToolRef(**args["ref"]),
                ManagedCallAddress.decode(args["address"]),
                args["arguments"],
                authorize,
                approval=approval,
                caller_domain_id=context.caller_domain_id,
            )
            if action == PLAN:
                assert isinstance(host, RecordingMetricsHost) and approval is None
                with closing(sqlite3.connect(host.database)) as db:
                    return ProviderResult(host.plan(call, db), "NO_EFFECT")
            return ProviderResult(
                await host.invoke(call), "EFFECT_OCCURRED" if call.ref == SAVE else "NO_EFFECT"
            )

        await Provider(
            worker.endpoint,
            worker.enrollment,
            schemes,
            open_handler=open_metrics,
            invoke_handler=invoke,
        ).serve()


if __name__ == "__main__":
    asyncio.run(run())
