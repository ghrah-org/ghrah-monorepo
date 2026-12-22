"""项目成员的授权与工具名称管理。"""

from ghrah.entity import ActionOutcome
from ghrah.service.ability import AbilityAccessService, InstanceMembersService


def _changed(result: ActionOutcome) -> ActionOutcome:
    return ActionOutcome(
        {**result.value, "changed": result.effect == "EFFECT_OCCURRED"}, result.effect
    )


class ProjectAbilityService:
    """授权修改实例成员池，别名操作复用通用绑定服务。"""

    def __init__(self, members: InstanceMembersService, access: AbilityAccessService) -> None:
        self._members = members
        self._access = access

    def grant(self, *, agent_id: str, ref: dict) -> ActionOutcome:
        """按成员的当前版本授予绑定。"""
        return _changed(self._members.set_member_bound(agent_id=agent_id, ref=ref, bind=True))

    def revoke(self, *, agent_id: str, ref: dict) -> ActionOutcome:
        """移除成员绑定并保留可见性。"""
        return _changed(self._members.set_member_bound(agent_id=agent_id, ref=ref, bind=False))

    def bind(self, *, agent_id: str, ref: dict, name: str) -> ActionOutcome:
        """把工具别名绑定到获准的成员。"""
        return _changed(self._access.bind(agent_id=agent_id, ref=ref, name=name))

    def unbind(self, *, agent_id: str, name: str) -> ActionOutcome:
        """撤销工具别名。"""
        return _changed(self._access.unbind(agent_id=agent_id, name=name))
