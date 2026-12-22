"""普通宿主的 Ask 渠道，只处理没有 Room 归属的问答。"""

from ghrah.entity.messages import READ_INPUT, RESPOND_INPUT
from ghrah.legacy.agents.entity.managed_input import HumanInputPort
from ghrah.legacy.agents.service.ask import ASK_KIND, ask_answers
from ghrah.legacy.agents.service.scheduler import AgentScheduler
from ghrah.legacy.core import Core
from ghrah.legacy.errors import CoreError
from ghrah_kernel.integration.identity import StaticIdentityConfig
from ghrah_kernel.provider import ProviderResult


async def _ask_only(kind: str) -> bool:
    return kind == ASK_KIND


class IndependentAsk:
    """按创建主体限制独立服务的代答范围，读取和答复分别要求入口许可。"""

    def __init__(
        self,
        core: Core,
        scheduler: AgentScheduler,
        identities: StaticIdentityConfig,
        service: str,
        responders: dict,
    ) -> None:
        self._core = core
        self._scheduler = scheduler
        self._readers: dict[str, set[str]] = {}
        self._responders: dict[str, set[str]] = {}
        if not isinstance(responders, dict):
            raise ValueError("human_input_responders 必须按创建服务列出答复服务")
        services = {
            s.subject_id: s.ref
            for s in identities.subjects
            if s.kind == "service" and s.issuer == "ghrah"
        }
        delegates = {}
        for name, names in responders.items():
            if (
                name not in services
                or not isinstance(names, list)
                or not all(isinstance(n, str) and n in services for n in names)
            ):
                raise ValueError("human_input_responders 只能引用已声明的服务")
            delegates[services[name]] = {services[n] for n in names}

        # 只计算有命名根的主体，复用 Kernel 对直接许可和组许可的合并规则。
        grants = {}
        for scope in identities.scopes:
            if scope.scope_id != "system" or "system" not in scope.namespaces:
                continue
            for principal in scope.subjects:
                try:
                    grant = identities.grant(principal, "system", service)
                except ValueError:
                    continue
                grants[principal] = grant["allowed_actions"]
        for owner in grants.keys() | delegates.keys():
            actors = {owner} | delegates.get(owner, set())
            self._readers[owner] = {p for p in actors if READ_INPUT in grants.get(p, ())}
            self._responders[owner] = {p for p in actors if RESPOND_INPUT in grants.get(p, ())}

    def channel(self, agent_id: str) -> HumanInputPort | None:
        """必须有人能读取问题且有人能提交答复，才允许暂停独立轮次。"""
        owner = self._core.agents.owner_of(agent_id)
        if self._readers.get(owner) and self._responders.get(owner):
            return _ask_only
        return None

    def read(
        self, principal: str, /, *, agent_id: str, branch_id: str, turn_id: str
    ) -> ProviderResult:
        """读取原分支和轮次下最近的 Ask 问题，不返回答案正文。"""
        owner = self._core.agents.owner_of(agent_id)
        if principal not in self._readers.get(owner, ()):
            raise CoreError("AGENT_NOT_FOUND", "没有可管理的 Agent")
        request = self._core.messages.human_inputs.latest(
            agent_id, branch_id, turn_id, kind=ASK_KIND
        )
        return ProviderResult(request, "NO_EFFECT")

    def respond(
        self,
        principal: str,
        /,
        *,
        agent_id: str,
        branch_id: str,
        turn_id: str,
        request_id: str,
        answers: list[dict] | None,
    ) -> ProviderResult:
        """按原请求提交答案或取消，只有状态变化时唤醒该 Agent。"""
        owner = self._core.agents.owner_of(agent_id)
        if principal not in self._responders.get(owner, ()):
            raise CoreError("AGENT_NOT_FOUND", "没有可管理的 Agent")
        result, changed = self._core.messages.human_inputs.respond(
            None,
            agent_id,
            branch_id,
            request_id,
            answers,
            kind=ASK_KIND,
            normalize=ask_answers,
            turn_id=turn_id,
        )
        if changed:
            self._scheduler.notify(agent_id)
        return ProviderResult(result, "EFFECT_OCCURRED" if changed else "NO_EFFECT")
