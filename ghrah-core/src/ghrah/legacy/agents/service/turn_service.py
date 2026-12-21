"""回合执行服务：领取一个轮次，驱动模型与工具循环，并原子地暂停或结算。

职责边界：
- ``TurnExecutor`` 只推进一个已经领取的投递；领取、结算与检查点持久化都交给
  ``MessageService`` / ``turn_control`` 完成。
- 模型请求与工具执行之间会重新核对领取、重建工具策略；外部等待统一经过
  ``TurnSignal``，因此硬暂停、取消和授权撤销都能在安全边界生效。
- 单轮所有可变状态收拢在 ``TurnExecution`` 中，执行器实例本身不保存某一轮的现场。
"""

import asyncio
import logging
import sqlite3
import traceback
from dataclasses import replace
from uuid import uuid4

from ghrah.legacy.ability.access import AbilityAccess
from ghrah.legacy.ability.records import (
    BoundTool,
    ToolRef,
)
from ghrah.legacy.agents.entity.directory import AgentRun
from ghrah.legacy.agents.entity.execution import TurnExecution
from ghrah.legacy.agents.entity.managed_effects import ManagedCallAddress
from ghrah.legacy.agents.entity.managed_input import HumanInputPort
from ghrah.legacy.agents.entity.model_usage import MeteredReply
from ghrah.legacy.agents.entity.termination import TurnCompletion
from ghrah.legacy.agents.entity.turn_contracts import TurnToolPolicy
from ghrah.legacy.agents.entity.turn_state import (
    ExecutionCheckpoint,
    ModelInput,
    ToolCall,
    ToolResult,
)
from ghrah.legacy.agents.service.action_chain import StepKind
from ghrah.legacy.agents.service.branch_compaction import BranchCompactions
from ghrah.legacy.agents.service.branch_tools import resolve_branch_tools
from ghrah.legacy.agents.service.errors import TurnStoppedError
from ghrah.legacy.agents.service.model_usage import ModelUsage
from ghrah.legacy.agents.service.ports import ToolModel
from ghrah.legacy.agents.service.skill_catalog import bound_skills_message
from ghrah.legacy.agents.service.tool_service import TurnToolService
from ghrah.legacy.agents.service.turn_budget import TurnBudget
from ghrah.legacy.agents.service.turn_signal import HardPauseError as _HardPauseError
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.chat.actor import (
    Message,
    ModelError,
)
from ghrah.legacy.communication.records import (
    DeliveryClaim,
    MessageKind,
    TurnRecord,
)
from ghrah.legacy.communication.service import MessageService
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier

logger = logging.getLogger(__name__)


class TurnExecutor:
    """在明确的投递领取范围内推进一个模型轮次。

    一轮执行的主链路：
    1. ``run_next`` 从队列领取队首投递，或由调用方直接传入已领取的
       ``DeliveryClaim``。
    2. ``execute`` 恢复/初始化 ``ExecutionCheckpoint``，交给 ``_generate``
       反复“请求模型 → 执行工具”，直到得到最终文本。
    3. ``execute`` 根据结果把轮次原子地结算为完成、暂停或失败；协程被取消时
       先中断领取再向上抛出。

    实例只注入长生命周期的协作者，可重复用于不同轮次。
    """

    def __init__(
        self,
        db: sqlite3.Connection,
        messages: MessageService,
        abilities: AbilityAccess,
        usage: ModelUsage,
        compactions: BranchCompactions,
    ) -> None:
        """组装轮次执行所需的协作对象。

        参数：
            db: 当前进程共享的 SQLite 连接，供受管工具台账等持久化使用。
            messages: 消息服务，同时暴露领取、上下文、动作链、暂停与结算入口。
            abilities: 能力访问门面，用于实时解析实例成员与授权。
            usage: 模型用量记录器，负责把模型回复/用量写入动作链。
            compactions: 分支压缩器；交给 ``TurnBudget`` 在输入超出预算时裁剪历史。
        """
        self._messages = messages
        # 动作链与消息共享同一服务，这里单独缓存入口，便于后续记录步骤节点。
        self._chains = messages.action_chains
        self._abilities = abilities
        self._usage = usage
        # 预算器决定每次请求前是否压缩输入；工具服务负责受管批次与旧通道工具执行。
        self._budget = TurnBudget(messages, compactions, usage)
        self._tools = TurnToolService(db, messages, abilities)

    def active_branch(self, run: AgentRun) -> str | None:
        """返回当前调用任务的轮次分支。

        执行器通过 ContextVar 找到当前正在运行的受管/兼容工具调用；没有在途调用时
        返回 None。命中后仍会用 ``require_claim`` 重新核对领取有效，再读取投递的
        ``branch_id``，避免已过期的调用看到旧分支。
        """
        current = self._tools.active_call(run)
        if current is None:
            return None
        return self._messages.require_claim(current.claim).delivery.branch_id

    def active_reply(self, run: AgentRun) -> tuple[str, str] | None:
        """读取当前工具调用的可见文本及本轮前一次可见回复。

        返回 ``(visible_text, previous_text)``：前者是当前工具调用附带的可见回复，
        后者是它之前最近一次非空可见文本。复用前先确认领取仍有效；当前没有在途
        调用时返回 None。
        """
        current = self._tools.active_call(run)
        if current is None:
            return None
        self._messages.require_claim(current.claim)
        return current.visible_text, current.previous_text

    def active_managed_call(self, run: AgentRun) -> ManagedCallAddress | None:
        """读取当前受管工具的可信地址并重新核对领取。

        地址包含绑定标识等受管调用上下文；旧通道工具调用没有该地址，返回 None。
        只有在领取仍然有效时才把地址交给调用方。
        """
        current = self._tools.active_call(run)
        if current is None:
            return None
        self._messages.require_claim(current.claim)
        return current.address

    def active_tool_policy(self, run: AgentRun, entry: ToolRef) -> TurnToolPolicy | None:
        """只向持有该系统入口的有效受管调用提供领取范围。

        参数：
            run: 当前正在执行的 Agent 运行。
            entry: 发起查询的系统入口；必须在当前领取策略的 ``managed`` 声明中，
                且其 ``binding_id`` 与当前调用地址一致。

        返回：
            命中时返回完整策略，否则返回 None，防止其他入口借在途调用读取本轮范围。
        """
        current = self._tools.active_call(run)
        if current is None or current.address is None:
            return None
        self._messages.require_claim(current.claim)
        policy = current.claim.tool_policy
        if policy and any(
            tool.ref == entry and tool.binding_id == current.address.binding_id
            for tool in policy.managed
        ):
            return policy
        return None

    async def run_next(self, run: AgentRun, model: ToolModel) -> TurnRecord | None:
        """领取并推进一个待处理轮次，调用之间重新校验领取与授权。

        队列为空时返回 None。每次推进都新建独立的 ``TurnSignal``，因为信号对象
        保存的是单轮执行期间的取消/硬暂停状态。
        """
        claim = self._messages.claim(run)
        if claim is None:
            logger.debug("没有待处理轮次 agent=%s", run.agent_id)
            return None
        return await self.execute(claim, model, TurnSignal())

    async def execute(
        self,
        claim: DeliveryClaim,
        model: ToolModel,
        signal: TurnSignal,
        *,
        human_input: HumanInputPort | None = None,
    ) -> TurnRecord:
        """推进已领取轮次，按其代次原子暂停或结算。

        参数：
            claim: 调用方已经持有的投递领取，携带冻结的轮次、配置、检查点与策略。
            model: 宿主模型端口。
            signal: 本轮的取消/硬暂停信号；外部等待都应经 ``signal.work`` 提交。
            human_input: 可选人类输入端口，受管工具需要等待人类回复时使用。

        返回：
            - 正常完成时返回完成记录；只有 ``REQUEST`` 消息才携带模型回复。
            - 暂停（运行期间被要求暂停或硬暂停）时返回带最新检查点的暂停记录。
            - ``TurnStoppedError`` 携带工具已结算好的记录，直接原样返回。

        异常：
            - ``STALE_AGENT_RUN`` / ``STALE_DELIVERY`` 说明领取或轮次已换代，不能
              在这里结算旧轮次，继续上抛。
            - 协程取消时尽力中断领取后重新抛出 ``CancelledError``。
        """
        # 把单轮现场集中到局部对象：领取快照、恢复/初始化的检查点、动作链头、人类输入端口。
        turn_id = claim.turn.turn_id
        execution = TurnExecution(
            claim, self._state(claim), self._chains.head(claim.turn), human_input
        )
        logger.info(
            "轮次开始 turn=%s agent=%s branch=%s delivery=%s resumed=%s",
            turn_id,
            claim.run.agent_id,
            claim.turn.delivery.branch_id,
            claim.turn.delivery.delivery_id,
            claim.checkpoint is not None,
        )
        try:
            # 生成阶段只修改 execution；正常返回意味着 state.reply 已有最终文本。
            await self._generate(execution, model, signal)
            # 生成期间外部可能新写入 pause_mode（例如用户点击暂停），必须重读领取再决定结算方式。
            if self._messages.require_claim(claim).delivery.pause_mode:
                logger.info("轮次暂停 turn=%s iter=%s", turn_id, execution.state.iterations)
                return self._messages.controls.suspend(claim, execution.head, execution.state)
            # 只有 REQUEST 消息需要回复正文；是否放宽大回复由模型端点能力决定。
            completed = self._messages.complete(
                claim,
                execution.state.reply if claim.turn.message.kind == MessageKind.REQUEST else None,
                expected_head=execution.head,
                allow_large_reply=getattr(model, "supports_large_reply", False) is True,
            )
            logger.info("轮次完成 turn=%s iter=%s", turn_id, execution.state.iterations)
            return completed
        except TurnStoppedError as stopped:
            # 工具已经把整轮结算完成（如结束任务、等待人类输入），返回那条已落库的记录。
            logger.info("轮次由工具结算 turn=%s state=%s", turn_id, stopped.turn.delivery.state)
            return stopped.turn
        except _HardPauseError:
            # 模型/预算等外部调用被硬暂停取消：保留当前链头与检查点供后续恢复。
            logger.info("轮次硬暂停 turn=%s iter=%s", turn_id, execution.state.iterations)
            return self._messages.controls.suspend(claim, execution.head, execution.state)
        except asyncio.CancelledError:
            # 宿主取消正在执行的协程：尽量释放仍归自己持有的领取，避免留下假占用。
            logger.warning("轮次被取消 turn=%s", turn_id)
            try:
                self._messages.abort_claim(claim)
            except CoreError as exc:
                # 领取已经过期/被回收时无需重复处理，其他错误照常暴露。
                if exc.code not in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                    raise
            raise
        except (CoreError, ModelError) as exc:
            # 领取或轮次已换代：不能把旧执行现场写成新代次的终态，交给上层重新领取。
            if exc.code in ("STALE_AGENT_RUN", "STALE_DELIVERY"):
                logger.warning("轮次领取已换代 turn=%s code=%s", turn_id, exc.code)
                raise
            current = self._messages.require_claim(claim)
            # 两类可恢复情形保存检查点：
            # 1. 执行期间有人请求暂停（软暂停或硬暂停标记）；
            # 2. 本轮原本从检查点恢复，但模型配置端点或纯文本对话能力现在不可用。
            if current.delivery.pause_mode or (
                claim.checkpoint is not None
                and exc.code in ("MODEL_CONFIGURATION_UNAVAILABLE", "CONVERSATION_UNAVAILABLE")
            ):
                logger.warning("轮次异常暂停 turn=%s code=%s", turn_id, exc.code)
                return self._messages.controls.suspend(
                    claim, execution.head, execution.state, reason=exc.code
                )
            # 其余错误构成本轮终态失败；diagnostic 保留完整堆栈，便于在消息详情里排障。
            logger.error("轮次失败 turn=%s code=%s error=%s", turn_id, exc.code, exc)
            return self._messages.fail(
                claim,
                exc.code,
                expected_head=execution.head,
                diagnostic="".join(traceback.TracebackException.from_exception(exc).format()),
            )

    def _state(self, claim: DeliveryClaim) -> ExecutionCheckpoint:
        """返回本轮执行起点：优先解码检查点，否则构造全新检查点。

        暂停恢复：
            领取的 ``checkpoint`` 序列化了当时的 inputs、迭代次数、回复与端点代次，
            直接解码即可从上次中断处继续。
        新轮次：
            inputs 先放可选系统提示词，再追加本轮上下文历史，最后追加当前用户消息；
            ``uncompressed_history`` 只记录中间那段可见历史，供预算压缩裁剪，
            不会误删系统提示词或当前用户提示词。
        """
        if claim.checkpoint is not None:
            # 新轮次 checkpoint 为 None；已有检查点时完整还原执行现场，而不是重新拼上下文。
            return ExecutionCheckpoint.decode(claim.checkpoint)
        config = claim.configuration.configuration
        inputs: list[ModelInput] = (
            [Message("system", config.system_prompt)] if config.system_prompt else []
        )
        # 历史区间从系统提示词之后开始，因此压缩只会裁剪真实对话历史。
        start = len(inputs)
        inputs.extend(self._messages.context(claim))
        history = (start, len(inputs))
        # 本轮用户提示固定追加在最后，不属于可压缩的旧历史。
        inputs.append(claim.turn.message.prompt())
        logger.info(f"上下文信息: \n{inputs}")
        return ExecutionCheckpoint(
            inputs, endpoint_revision=claim.endpoint_revision, uncompressed_history=history
        )

    def _refresh_tool_policy(self, execution: TurnExecution, model: ToolModel) -> None:
        """每次模型调用前直接从实例成员池重建声明与可达范围。

        只替换 ``execution.claim`` 上的 ``tool_policy`` 快照，不改动其他字段；原先
        没有策略的轮次（纯文本对话或旧轮次）保持原样，避免凭空注入工具。

        - 受管通道读取 ``managed`` 声明，旧通道读取 ``legacy`` 声明；
        - 受管通道还要求端点当前仍报告与领取时一致的 ``supports_tool_calls``；
        - ``exclusive`` 为真或本轮存在可声明工具时，才把解析出的目标暴露给本轮；
        - 对话成员同样实时刷新，只保留仍有绑定且宿主提供实现的纯文本回复能力。
        """
        claim = execution.claim
        original = claim.tool_policy
        if original is None:
            return
        # 从实例当前绑定实时解析，因此执行中途被撤销或变更的成员会立即从声明中消失。
        current = resolve_branch_tools(
            self._abilities, claim.run.agent_id, claim.configuration.configuration
        )
        managed_mode = getattr(model, "managed_tool_calls", False) is True
        supports = getattr(model, "supports_tool_calls", False) is True
        # 模型走哪条通道，就只向它声明该通道对应的工具集合。
        selected = current.managed if managed_mode else current.legacy
        # 只有受管通道需要工具调用能力；旧通道由执行器逐个调用，因此恒为可用。
        allowed = supports if managed_mode else True
        # 端点能力漂移检查：领取时记录过 supports_tool_calls 且与当前不符，说明配置已变；
        # 或者本轮解析出受管工具，但端点现在声明不支持工具调用，同样不能继续。
        if (
            managed_mode
            and original.supports_tool_calls not in (None, supports)
            or managed_mode
            and selected
            and not supports
        ):
            raise CoreError("MODEL_CONFIGURATION_UNAVAILABLE", "模型端点的工具能力与领取时不一致")
        # exclusive 在领取时固定为真，或本轮存在可声明工具，就由本轮独占工具通道；
        # 否则所有目标集合保持为空，只走纯文本回复。
        exclusive = original.exclusive or bool(selected)
        # 只保留当前实例仍授予且宿主确实装配了回复实现的对话能力。
        conversation = tuple(
            ref
            for ref in self._abilities.granted_members(claim.run.agent_id)
            if self._abilities.conversation_available(ref)
        )
        # 新建策略快照并替换到 execution.claim；原领取对象与 original 保持不变，出错时可回退。
        execution.claim = replace(
            claim,
            tool_policy=original.model_copy(
                update={
                    "conversation": conversation,
                    "managed": current.managed if exclusive and allowed else (),
                    "legacy": current.legacy if exclusive and allowed else (),
                    "direct_targets": current.direct_targets if exclusive and allowed else (),
                    "on_demand_targets": current.on_demand_targets
                    if exclusive and allowed and current.managed
                    else (),
                }
            ),
        )

    async def _generate(
        self, execution: TurnExecution, model: ToolModel, signal: TurnSignal
    ) -> None:
        """反复调用模型并执行工具，直到 ``execution.state.reply`` 写入最终文本。

        ``execution`` 是本轮唯一可变现场：``claim`` 是冻结领取快照（run/turn/配置/
        检查点/工具策略），``state`` 是可持久化检查点（``inputs`` 为 Message、
        ToolCall、ToolResult 序列，最终回复写回 ``reply``），``head`` 是动作链头，
        ``human_input`` 是人类输入端口。model 为宿主模型端口：按
        ``managed_tool_calls`` 选择受管/兼容通道，``step_for_turn(inputs, tools,
        call_id)`` 优先于 ``step(inputs, tools)``。signal 是本轮 TurnSignal，外部
        等待经 ``signal.work`` 提交；硬暂停只取消在途调用并由 ``execute`` 保存检查点。

        正常返回的唯一条件是 ``state.reply`` 被写入最终文本；每次模型回复与工具
        步骤都会推进 ``head``（动作链可追溯）；``CoreError``/``ModelError`` 由
        ``execute`` 结算为暂停或失败，``STALE_*`` 与取消继续上抛。
        """
        claim, state = execution.claim, execution.state
        turn_id = claim.turn.turn_id
        prepare = getattr(model, "prepare", None)
        managed = getattr(model, "managed_tool_calls", False) is True
        if callable(prepare):
            # 可选端点预检：探测/刷新端点代次并写回检查点，耗尽重试会以 ModelError 上抛。
            state.endpoint_revision = await signal.work(prepare(state.endpoint_revision))
        logger.info(f"state: \n{state}")
        # 首次按当前实例绑定重建策略，并选出模型通道对应的工具声明。
        self._refresh_tool_policy(execution, model)
        claim = execution.claim
        policy = claim.tool_policy
        tools = (policy.managed if managed else policy.legacy) if policy is not None else ()
        if claim.checkpoint is not None and not tools:
            # 恢复的轮次若已无任何可声明工具，就只剩纯文本对话一条路，先核对模型与授权。
            self._require_conversation(claim, model)
        # 真正开始前再核对领取与暂停意图，避免在预检/刷新期间被暂停后仍继续请求。
        if self._messages.require_claim(claim).delivery.pause_mode:
            return
        # 恢复最近一次带非空可见文本的 ToolCall 记录，作为后续工具调用的 previous_text。
        previous_text = next(
            (
                item.visible_text
                for item in reversed(state.inputs)
                if isinstance(item, ToolCall) and item.visible_text.strip()
            ),
            "",
        )
        if managed:
            # 受管通道可能在检查点里停在工具批次中间：先把已登记批次续跑完，再请求模型。
            previous_text = await self._tools.resume_tool_batch(execution, signal, previous_text)
        # 已出现过的工具调用标识；从恢复的历史重建，防止模型重放或覆盖已有结果。
        seen = {item.call_id for item in state.inputs if isinstance(item, ToolCall)}
        # max_iterations < 0 表示不限次数；否则预算只统计模型请求次数，不按工具个数计。
        budget = claim.configuration.configuration.max_iterations
        # 循环不变量：每次迭代最多发起一次模型请求；要么得到最终 reply 返回，要么执行完工具继续。
        while state.reply is None and not self._messages.require_claim(claim).delivery.pause_mode:
            if budget >= 0 and state.iterations >= budget:
                logger.warning("轮次预算耗尽 turn=%s iter=%s", turn_id, state.iterations)
                raise CoreError("TURN_BUDGET_EXHAUSTED", "轮次已用尽迭代预算")
            # 每轮请求前都刷新授权与声明：中途被撤销的成员不能继续出现在工具列表里。
            self._refresh_tool_policy(execution, model)
            policy = execution.claim.tool_policy
            # 每次请求前从实例绑定重建声明：受管通道取 managed，旧通道取 legacy。
            tools = (policy.managed if managed else policy.legacy) if policy is not None else ()
            logger.info(f"tools: \n{tools}")
            # 本次模型请求的唯一标识：同时用于动作链节点、受管工具台账和用量关联。
            call_id = uuid4().hex
            # Skill 不占 tools 槽位，而是作为额外的 user 消息追加在本轮 inputs 末尾。
            reminder = bound_skills_message(self._abilities, claim.run.agent_id)
            # requested 只用于本次请求，是临时视图；Skill 提醒不写回持久化的 state.inputs。
            requested = (*state.inputs, reminder) if reminder is not None else tuple(state.inputs)
            # 预算准备时机：受管通道每轮都可能需要压缩；旧通道只在首轮纯文本（无工具）时准备。
            if managed or (state.iterations == 0 and not tools):
                await self._budget.prepare(
                    execution, model, signal, tools, call_id, managed=managed, reminder=reminder
                )
                # prepare 期间可能压缩输入，或外部已写入暂停意图；此时不再发起模型请求。
                if self._messages.require_claim(claim).delivery.pause_mode:
                    return
            # 先记 model_requested 再调用模型：即使调用异常/被取消，动作链上也能看到请求已发出。
            self._step(execution, "model_requested", call_id=call_id)
            logger.info("模型请求 turn=%s call=%s tools=%s", turn_id, call_id, len(tools))
            try:
                answer = await signal.work(_model_step(model, requested, tools, call_id))
            except ModelError as exc:
                # 模型报错也补记一条带 error_code 的 model_replied，保持动作链请求/回复成对。
                self._step(execution, "model_replied", call_id=call_id, error_code=exc.code)
                logger.warning("模型请求失败 turn=%s call=%s code=%s", turn_id, call_id, exc.code)
                raise
            # 只有真正收到模型响应才计一次迭代；随后把用量/回复写入动作链并推进 head。
            state.iterations += 1
            # MeteredReply 是受管通道的统一回执，可能携带文本、工具批次或错误/诊断。
            receipt = answer if isinstance(answer, MeteredReply) else None
            execution.head = self._usage.record_reply(
                self._chains, claim, execution.head, answer, call_id
            )
            if receipt:
                if receipt.error is not None:
                    # 回执内错误按模型错误抛出，并把诊断作为异常附注保留。
                    error = ModelError(receipt.error)
                    logger.warning(
                        "模型回执错误 turn=%s call=%s code=%s", turn_id, call_id, receipt.error
                    )
                    if receipt.diagnostic:
                        error.add_note(receipt.diagnostic)
                    raise error
                if receipt.tool_calls:
                    # 受管工具调用必须走受管通道且本轮确有工具声明，防止模型凭空造工具。
                    if not managed or not tools:
                        raise CoreError("ABILITY_DENIED", "模型未获得受管工具声明")
                    names = ",".join(call.name for call in receipt.tool_calls)
                    logger.info("计划工具批次 turn=%s call=%s tools=%s", turn_id, call_id, names)
                    # 整批落台账后逐个恢复执行（含恢复中断批次），完成后回到循环等待下一次模型回复。
                    self._tools.plan_tool_batch(execution, receipt.tool_calls, tools, seen)
                    previous_text = await self._tools.resume_tool_batch(
                        execution, signal, previous_text
                    )
                    logger.info("工具批次完成 turn=%s call=%s", turn_id, call_id)
                    continue
                # 回执没有工具调用也没有错误，则其文本就是模型最终回复。
                answer = receipt.text
            if isinstance(answer, str):
                # 纯文本回复：返回前再确认模型与当前授权仍允许对话，防止恢复后能力被撤销。
                self._require_conversation(claim, model)
                logger.info("模型最终回复 turn=%s call=%s chars=%s", turn_id, call_id, len(answer))
                state.reply = answer
                return
            # 到这里是旧通道直接返回的对象：只接受带字符串 visible_text 的结构化 ToolCall。
            if (
                managed
                or not isinstance(answer, ToolCall)
                or not isinstance(answer.visible_text, str)
            ):
                raise CoreError("INVALID_MODEL_OUTPUT", "模型返回了无效的轮次动作")
            # call_id 必须是合法标识符，且此前未出现在本轮历史中，避免重放/覆盖已有结果。
            identifier(answer.call_id, "工具调用标识")
            if answer.call_id in seen:
                raise CoreError("INVALID_TOOL_SEQUENCE", "工具调用标识重复")
            # 只允许调用本轮已声明的工具名；声明本身来自刚才基于实时授权的解析结果。
            tool = next((item for item in tools if item.name == answer.name), None)
            if tool is None:
                raise CoreError("ABILITY_DENIED", "模型请求了未获授的工具")
            # 旧通道单工具执行：记录请求/返回节点、处理硬暂停；若工具直接结束整轮则返回终止文本。
            logger.info("调用工具 call=%s tool=%s", answer.call_id, answer.name)
            result = await self._tools.execute_tool(execution, signal, tool, answer, previous_text)
            if isinstance(result, TurnCompletion):
                logger.info("工具结束轮次 call=%s tool=%s", answer.call_id, answer.name)
                state.reply = result.text
                return
            # 普通工具结果：仅非空可见文本才更新 previous_text，随后登记标识并成对追加输入。
            if answer.visible_text.strip():
                previous_text = answer.visible_text
            seen.add(answer.call_id)
            state.inputs.extend((answer, ToolResult(answer.call_id, result)))
            logger.info("工具返回 call=%s tool=%s", answer.call_id, answer.name)

    def _step(self, execution: TurnExecution, kind: StepKind, **fields: str | None) -> None:
        """在动作链当前头之后追加一个步骤节点，并把 ``execution.head`` 推进到新节点。

        参数：
            execution: 当前轮次现场；提供领取、链头，并接收新链头。
            kind: 节点类型（如 ``model_requested`` / ``model_replied``）。
            fields: 写入节点的附加字符串字段，例如 ``call_id``、``error_code``。

        动作链以 ``expected_head`` 做乐观并发校验：若本轮链头已被其他执行者推进，
        这里会抛出领取过期类错误，而不会覆盖别人的步骤。
        """
        execution.head = self._chains.step(
            execution.claim, kind, expected_head=execution.head, **fields
        )

    def _require_conversation(self, claim: DeliveryClaim, model: ToolModel) -> None:
        """确认当前轮次可以产生纯文本回复，否则抛出 ``CONVERSATION_UNAVAILABLE``。

        授权判断分两种情况：
            - 领取上没有 ``tool_policy``（纯对话或旧轮次）：直接按实例成员实时判断；
            - 有策略快照：要求 ``policy.conversation`` 中至少一个成员当前仍有宿主
              实现，且 ``explain`` 给出允许结论。

        除授权外，模型端口本身也必须声明 ``supports_conversation=True``。
        """
        policy = claim.tool_policy
        allowed = (
            self._abilities.allows_conversation(claim.run)
            if policy is None
            else any(
                # 策略里的对话成员只是领取时快照；仍要重查实现存在与实时授权。
                self._abilities.conversation_available(ref)
                and self._abilities.explain(claim.run.agent_id, ref).allowed
                for ref in policy.conversation
            )
        )
        # 模型端能力与能力授权缺一不可。
        if getattr(model, "supports_conversation", False) is not True or not allowed:
            raise CoreError("CONVERSATION_UNAVAILABLE", "当前轮次未启用纯文本对话")


async def _model_step(
    model: ToolModel, inputs: tuple[ModelInput, ...], tools: tuple[BoundTool, ...], call_id: str
) -> str | ToolCall | MeteredReply:
    """向模型端口发起一次请求，并统一错误类型。

    受管通道优先调用 ``step_for_turn(inputs, tools, call_id)``，让模型回执与本次
    请求标识关联；否则退回兼容接口 ``step(inputs, tools)``。

    参数：
        model: 宿主模型端口。
        inputs: 本次请求的完整输入序列（含临时追加的 Skill 提醒）。
        tools: 本轮已声明且可用的工具集合。
        call_id: 本次模型请求的关联标识。

    返回：
        模型端口返回的 ``str``、``ToolCall`` 或 ``MeteredReply``，原样交给调用方处理。

    异常：
        ``ModelError`` 原样上抛；其他普通异常包装为 ``MODEL_FAILED`` 并保留原始
        异常作为 ``__cause__``。``CancelledError`` 等 BaseException 不在此处拦截，
        以便 ``TurnSignal`` 识别硬暂停取消并转换为 ``HardPauseError``。
    """
    try:
        # 优先走带请求标识的受管入口，使回执、工具批次与动作链共享同一个 call_id。
        step_for_turn = getattr(model, "step_for_turn", None)
        if callable(step_for_turn):
            return await step_for_turn(inputs, tools, call_id)
        return await model.step(inputs, tools)
    except ModelError:
        raise
    except Exception as exc:
        # 网络/SDK/解码等普通异常统一归为模型失败，保留原始异常链便于排障。
        raise ModelError("MODEL_FAILED") from exc
