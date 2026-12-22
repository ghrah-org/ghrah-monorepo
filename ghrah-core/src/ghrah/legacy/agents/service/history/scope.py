"""按提交上界、分支父链和轮次事实确定历史的可见范围。"""

from dataclasses import dataclass

from ghrah.legacy.communication.records import RoomAddress, TurnRecord
from ghrah.legacy.errors import CoreError
from ghrah.legacy.validation import identifier

from .ports import BranchReader, EventReader, HistoryReader


@dataclass(frozen=True, slots=True)
class BranchScope:
    """查询上界与该位置对应的分支头。"""

    agent_id: str
    branch_id: str
    through: int
    head_node_id: str


@dataclass(frozen=True, slots=True)
class TurnScope(BranchScope):
    """原轮次所在的分支与派生分支实际可见的截止位置。"""

    turn_id: str
    source_branch_id: str
    visible_through: int
    clipped: bool


def history_position(reader: EventReader, agent_id: str, through: int | None) -> int:
    """省略上界时取本 Agent 的末位置，显式上界只接受零或批次末位置。"""
    identifier(agent_id, "Agent 标识")
    if through is None:
        return reader.latest(agent_id)
    if type(through) is not int or not 0 <= through < 2**63:
        raise CoreError("INVALID_ARGUMENT", "日志截止位置无效")
    if through and not reader.ends_batch(agent_id, through):
        raise CoreError("INVALID_ARGUMENT", "截止位置必须是该 Agent 一次提交的末尾")
    return through


def branch_scope(
    reader: HistoryReader, agent_id: str, branch_id: str, through: int | None
) -> BranchScope:
    """按事件位置定位当时的链头，派生之初沿用来源节点。"""
    identifier(branch_id, "分支标识")
    end = history_position(reader, agent_id, through)
    head = reader.head(agent_id, branch_id, end)
    if not head:
        raise CoreError("BRANCH_NOT_FOUND", "该位置没有可读的分支头")
    return BranchScope(agent_id, branch_id, end, head)


def visible_turn(
    reader: BranchReader,
    agent_id: str,
    branch_id: str,
    head_id: str,
    turn_id: str,
    room: RoomAddress | None = None,
    *,
    through: int,
) -> tuple[TurnRecord, int, bool]:
    """固定原分支可见位置。派生点以后的回执和结算不能反向补入。"""
    turn = reader.turn(agent_id, turn_id)
    source = turn.delivery.branch_id
    if room is not None and turn.message.room != room:
        raise CoreError("TURN_NOT_FOUND", "轮次不属于当前渠道")
    anchor = reader.prefix(agent_id, head_id, source)
    if anchor is None:
        raise CoreError("TURN_NOT_FOUND", "轮次不属于该分支的历史")
    if not reader.started(turn_id, through):
        raise CoreError("TURN_NOT_FOUND", "该位置尚未创建轮次")
    if source == branch_id:
        return turn, through, False
    cutoff = min(through, reader.fork_cutoff(branch_id, source))
    terminal = reader.terminal(agent_id, turn_id, cutoff)
    if terminal and terminal.turn_id == turn_id and terminal.sequence <= anchor.sequence:
        return turn, cutoff, False
    if anchor.turn_id != turn_id:
        raise CoreError("TURN_NOT_FOUND", "轮次不属于该分支的历史")
    position = reader.position(anchor.event_id)
    if position is None or position > cutoff:
        raise CoreError("HISTORY_UNAVAILABLE", "派生节点对应的历史位置无效")
    return turn, position, True


def turn_scope(
    reader: HistoryReader,
    agent_id: str,
    branch_id: str,
    turn_id: str,
    through: int | None,
) -> TurnScope:
    """一次确定轮次和迭代共用的分支范围与裁剪状态。"""
    identifier(turn_id, "轮次标识")
    branch = branch_scope(reader, agent_id, branch_id, through)
    turn, cutoff, clipped = visible_turn(
        reader, agent_id, branch_id, branch.head_node_id, turn_id, through=branch.through
    )
    return TurnScope(
        agent_id=agent_id,
        branch_id=branch_id,
        through=branch.through,
        head_node_id=branch.head_node_id,
        turn_id=turn_id,
        source_branch_id=turn.delivery.branch_id,
        visible_through=cutoff,
        clipped=clipped,
    )
