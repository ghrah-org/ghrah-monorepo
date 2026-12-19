"""旧库和 Core 集成样本用真实受理、登记端口分步制造中断。"""

from ghrah_subject.agent_store import AgentStore
from ghrah_subject.bootstrap.composition import creation_registry
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.entity.creation import CoreReceipt
from ghrah_subject.routing.template_models import decode
from ghrah_subject.serialization import encode
from ghrah_subject.storage import Write


class CreationFixture(AgentStore):
    def __init__(self, db):
        super().__init__(db)
        self.creations = creation_registry(db)
        self.intents = {}

    def prepare(
        self,
        principal,
        request_id,
        project_id,
        template_id,
        template_revision,
        name,
        description,
        abilities,
    ):
        request = decode(
            ProjectAgentCreateInputDTO,
            dict(
                request_id=request_id,
                project_id=project_id,
                template_id=template_id,
                template_revision=template_revision,
                name=name,
                description=description,
                abilities=abilities,
            ),
        )
        accepted = self.creations.accept(principal, request)
        self.intents[accepted.intent.payload.request_id] = accepted.intent
        return encode(
            accepted.intent.payload
        ), accepted.relation.agent_id if accepted.relation else None

    def finish(self, core_request, agent):
        registered = self.creations.register(
            self.intents[core_request], CoreReceipt(core_request, agent, "EFFECT_OCCURRED")
        )
        return Write(encode(registered.value), registered.changed)


def creation_dispatcher(db, caller, target="core"):
    """为直接构造项目协议的测试显式装配旧清单的创建服务。"""
    from ghrah_subject.bootstrap.composition import project_agents
    from ghrah_subject.bootstrap.room_queries import room_queries
    from ghrah_subject.routing.dispatch import Dispatcher
    from ghrah_subject.routing.facades.project_agents import ProjectAgentFacade
    from ghrah_subject.routing.facades.templates import TemplateFacade

    agents, _ = project_agents(db, caller, target, {})
    return Dispatcher(
        {TemplateFacade: None, ProjectAgentFacade: agents, **room_queries(db).bindings(True)}
    )
