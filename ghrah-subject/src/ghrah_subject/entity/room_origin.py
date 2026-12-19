"""已由原投递回执核实的来源。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DeliveryOrigin:
    project_id: str
    room_id: str
    agent_id: str
    branch_id: str
    message_id: str
    delivery_id: str
    turn_id: str | None
