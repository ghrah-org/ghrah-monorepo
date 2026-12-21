"""为受管运行装配项目模型，核验现有项目恢复及附件权限。"""

from functools import partial

from ghrah.adapters.kernel.model_inputs import ProjectModelInputs
from ghrah.entity.messages import ROOM_INPUT_KINDS as INPUT_KINDS
from ghrah.legacy.agents.entity.branch_compaction_queue import BranchCompactionLease
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.turn_contracts import (
    ModelCandidate,
    ModelToolSupport,
)
from ghrah.legacy.agents.entity.turn_state import ExecutionCheckpoint
from ghrah.legacy.agents.service.scheduler import RunExecution
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.records import DeliveryClaim
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah.project_runtime.contracts import PROJECT_MOUNT
from ghrah.project_runtime.manager_contract import TURN_ADMISSION
from ghrah.project_runtime.project_model import ProjectTextModel
from ghrah.project_runtime.provider_calls import call_provider
from ghrah.project_runtime.room_model_assets import RoomModelAssets
from ghrah_kernel.kernel_client import KernelClient


class ProjectExecution:
    """为项目实例构造带权限核验的执行策略。"""

    def __init__(
        self,
        core: Core,
        caller: KernelClient,
        assets: RoomModelAssets,
        model_inputs: ProjectModelInputs,
    ) -> None:
        self._core = core
        self._caller = caller
        self._assets = assets
        self._model_inputs = model_inputs

    def project_run(self, run: AgentRun, domain: str, path: str) -> RunExecution:
        """为已获接纳的项目实例绑定模型与现有授权检查。"""
        model = ProjectTextModel(
            self._caller,
            path,
            domain,
            run,
            self._assets,
            self._core.agents.get(run.agent_id).model_endpoint,
            model_inputs=self._model_inputs,
        )
        return _ProjectRun(self._core, model, self._caller, run)


class _ProjectRun(RunExecution[ProjectTextModel]):
    def __init__(
        self, core: Core, model: ProjectTextModel, caller: KernelClient, run: AgentRun
    ) -> None:
        super().__init__(core, model)
        self._caller = caller
        self._run = run

    async def probe(self, candidate: ModelCandidate) -> ModelToolSupport:
        """按候选分支配置探测模型能力。"""
        endpoint = self._model.for_tool_probe(candidate.endpoint, candidate.tools_override)
        revision = await endpoint.prepare(None)
        return ModelToolSupport(candidate, revision, endpoint.supports_tool_calls)

    async def compact(self, lease: BranchCompactionLease) -> None:
        """生成和采用摘要前均检查项目权限。"""
        await self._core.branch_compactions.compact(
            lease,
            self._model.for_compaction(
                lease.model_endpoint, lease.model_options, step_timeout=lease.communication_timeout
            ),
            partial(self._require_admission, lease.branch_id, None),
        )

    async def execute(self, claim: DeliveryClaim, signal: TurnSignal) -> None:
        """恢复前复核项目权限，按本次领取准备模型和人类输入。"""
        if claim.checkpoint is not None and not await self._check_resume(claim, claim.checkpoint):
            return
        await self._core.run_claim(
            claim,
            self._model.for_claim(claim),
            signal,
            human_input=partial(self._room_input_available, claim),
        )

    async def _admission(self, claim: DeliveryClaim) -> dict:
        turn = claim.turn
        room = turn.message.room
        return await self._read_admission(
            turn.delivery.branch_id,
            room.room_id if room else None,
        )

    async def _room_input_available(self, claim: DeliveryClaim, kind: str) -> bool:
        if claim.turn.message.room is None or kind not in INPUT_KINDS:
            return False
        try:
            return (await self._admission(claim)).get("human_input") is True
        except CoreError:
            return False

    async def _check_resume(self, claim: DeliveryClaim, checkpoint: str) -> bool:
        try:
            result = await self._admission(claim)
            if result.get("admitted") is not True:
                raise CoreError("TURN_ADMISSION_UNAVAILABLE", "无法核实轮次继续权限")
        except CoreError as exc:
            self._core.messages.controls.suspend(
                claim,
                self._core.action_chains.head(claim.turn),
                ExecutionCheckpoint.decode(checkpoint),
                reason="TURN_ADMISSION_UNAVAILABLE"
                if exc.code == "PROVIDER_UNAVAILABLE"
                else exc.code,
            )
            return False
        return True

    async def _require_admission(
        self,
        branch_id: str,
        room_id: str | None,
    ) -> None:
        result = await self._read_admission(branch_id, room_id)
        if result.get("admitted") is not True:
            raise CoreError("TURN_ADMISSION_UNAVAILABLE", "无法核实分支执行权限")

    async def _read_admission(self, branch_id: str, room_id: str | None) -> dict:
        return await call_provider(
            self._caller,
            PROJECT_MOUNT,
            TURN_ADMISSION,
            {
                "agent_id": self._run.agent_id,
                "instance_id": self._run.instance_id,
                "branch_id": branch_id,
                "room_id": room_id,
            },
            timeout_ms=2000,
        )
