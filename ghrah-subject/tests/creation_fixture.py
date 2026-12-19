"""旧库和 Core 集成样本用真实受理、登记端口分步制造中断。"""

from ghrah_subject.adapters.persistence.creation_store import SQLiteCreationStore
from ghrah_subject.agent_store import AgentStore
from ghrah_subject.entity import ProjectAgentCreateInputDTO
from ghrah_subject.entity.creation import CoreReceipt
from ghrah_subject.routing.template_models import decode, encode
from ghrah_subject.storage import Write


class CreationFixture(AgentStore):
    def __init__(self, db):
        super().__init__(db)
        self.creations = SQLiteCreationStore(db)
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
